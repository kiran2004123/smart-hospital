"""Execute all 5 End-to-End Scenarios (Section 8) + live Azure LLM check and record evidence."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Populate Azure OpenAI config from az CLI if available so evidence shows real gpt-5-nano call
try:
    os.environ["AOAI_ENDPOINT"] = subprocess.check_output(
        ["az", "cognitiveservices", "account", "show", "-g", "Azure", "-n", "aoai-smarthosp-sh23", "--query", "properties.endpoint", "-o", "tsv"],
        text=True, shell=True, timeout=15
    ).strip()
    os.environ["AOAI_API_KEY"] = subprocess.check_output(
        ["az", "cognitiveservices", "account", "keys", "list", "-g", "Azure", "-n", "aoai-smarthosp-sh23", "--query", "key1", "-o", "tsv"],
        text=True, shell=True, timeout=15
    ).strip()
    os.environ["CHAT_DEPLOYMENT"] = "gpt-5-nano"
except Exception:
    pass

from common.auth import create_access_token
from agents.orchestrator.app.main import app as orc_app
from services.appointment.app.main import app as apt_app
from services.emr.app.main import app as emr_app
from services.lab.app.main import app as lab_app
from services.pharmacy.app.main import app as pha_app
from services.billing.app.main import app as bil_app
from services.bed_ward.app.main import app as bed_app


def _h(role: str, uid: str, pid: str | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid, role, pid)}"}


def main() -> None:
    orc = TestClient(orc_app)
    apt = TestClient(apt_app)
    emr = TestClient(emr_app)
    lab = TestClient(lab_app)
    pha = TestClient(pha_app)
    bil = TestClient(bil_app)
    bed = TestClient(bed_app)

    pat_h = _h("patient", "patient1", "PAT-1001")
    rec_h = _h("receptionist", "reception1")
    doc_h = _h("doctor", "doctor1")
    lab_h = _h("lab_technician", "lab1")
    pha_h = _h("pharmacist", "pharma1")
    nur_h = _h("nurse", "nurse1")
    bil_h = _h("billing_officer", "bill1")
    adm_h = _h("administrator", "admin1")

    lines = [
        "# End-to-End Scenarios Evidence (Section 8 & 12.1)",
        "",
        f"Captured on `{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}`.",
        "",
    ]

    # Scenario 1 + Live gpt-5-nano FAQ
    faq = orc.post("/v1/agent/chat", json={"query": "What are visiting hours?"}, headers=pat_h)
    s1 = orc.post("/v1/agent/chat", json={"query": "Book dermatology slot", "context": {"confirmed": True}}, headers=pat_h)
    lines.append("## Scenario 1: Patient Concierge Booking & Policy FAQ (Live `gpt-5-nano`)")
    lines.append(f"- **FAQ Response (`x-correlation-id={faq.headers.get('x-correlation-id')}`, `x-trace-id={faq.headers.get('x-trace-id')}`):** {faq.json()['response']['message']}")
    lines.append(f"- **Confirmed Booking (`{s1.json()['target_agent']}`):** {s1.json()['response']['message']}\n")

    # Scenario 2: Walk-in consultation + lab + prescription + dispense
    booked = apt.post("/v1/appointments", json={"patient_id": "PAT-1001", "doctor_id": "D-17", "department": "Dermatology", "slot_time": "2026-12-30T10:00:00Z"}, headers=rec_h).json()
    chk = apt.post(f"/v1/appointments/{booked['appointment_id']}/checkin", headers=rec_h).json()
    enc = emr.post("/v1/encounters", json={"patient_id": "PAT-1001", "doctor_id": "D-17", "complaints": "Skin rash", "allergies": ["penicillin"]}, headers=doc_h).json()
    ord_r = emr.post(f"/v1/encounters/{enc['encounter_id']}/orders", json={"tests": ["HB"]}, headers=doc_h).json()
    res_r = lab.post(f"/v1/lab/orders/{ord_r['order_id']}/results", json={"test_code": "HB", "value": 11.2, "patient_id": "PAT-1001"}, headers=lab_h).json()
    prx = emr.post("/v1/prescriptions", json={"encounter_id": enc["encounter_id"], "patient_id": "PAT-1001", "items": [{"drug_id": "DRG-002", "qty": 2}]}, headers=doc_h).json()
    disp = pha.post("/v1/dispense", json={"prescription_id": prx["prescription_id"], "patient_id": "PAT-1001", "items": [{"drug_id": "DRG-002", "qty": 2}]}, headers=pha_h).json()
    lines.append("## Scenario 2: Walk-In Consultation, Lab & Pharmacy")
    lines.append(f"- **Checked In:** `{chk['appointment_id']}` -> Encounter `{enc['encounter_id']}` -> Lab `{res_r['result_id']}` (abnormal=`{res_r['abnormal']}`) -> Dispense `{disp['status']}` (`amount={disp['amount']}`).\n")

    # Scenario 3: Critical Lab Escalation
    crit_ord = emr.post(f"/v1/encounters/{enc['encounter_id']}/orders", json={"tests": ["K"]}, headers=doc_h).json()
    crit_res = lab.post(f"/v1/lab/orders/{crit_ord['order_id']}/results", json={"test_code": "K", "value": 6.8, "patient_id": "PAT-1001"}, headers=lab_h).json()
    crit_ai = orc.post("/v1/agent/chat", json={"query": "Review critical potassium", "context": {"agent": "lab_results", "test_code": "K", "value": 6.8}}, headers=doc_h).json()
    app_res = orc.post(f"/v1/agent/approvals/{crit_ai['thread_id']}", json={"approved": True, "reason": "Doctor approved explanation"}, headers=doc_h).json()
    lines.append("## Scenario 3: Critical Lab Value Escalation")
    lines.append(f"- **Critical Result:** `{crit_res['result_id']}` (`K=6.8`), Agent Alert: `{crit_ai['response']['message']}`, Approval Audit Recorded: `{app_res['audit_recorded']}`.\n")

    # Scenario 4: Admission, Discharge & Sequential Chain + Billing
    adm = bed.post("/v1/admissions", json={"patient_id": "PAT-1002", "bed_id": "WARD-A-B2"}, headers=nur_h).json()
    dis = bed.post(f"/v1/admissions/{adm['admission_id']}/discharge", headers=nur_h).json()
    chain = orc.post("/v1/agent/chains/discharge", json={"patient_id": "PAT-1002", "encounter_id": enc["encounter_id"]}, headers=doc_h).json()
    inv = bil.post("/v1/invoices", json={"patient_id": "PAT-1002", "visit_type": "ipd"}, headers=bil_h).json()
    lines.append("## Scenario 4: Admission, Discharge Chain & Billing")
    lines.append(f"- **Admission:** `{adm['admission_id']}` -> Discharged (`{dis['status']}`) -> Chain `{chain['chain']}` -> Invoice `{inv['invoice_id']}` (`total={inv['total_amount']}`).\n")

    # Scenario 5: Surge Operations Parallel Fan-Out
    ops = orc.post("/v1/agent/chains/operations-brief", headers=adm_h).json()
    lines.append("## Scenario 5: Surge Brief & Parallel Fan-Out")
    lines.append(f"- **Brief:** {ops['brief']['message']} (`citations={ops['brief']['citations']}`)\n")

    out = Path(__file__).resolve().parents[1] / "docs" / "e2e_scenarios_evidence.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
