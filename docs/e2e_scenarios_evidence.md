# End-to-End Scenarios Evidence (Section 8 & 12.1)

Captured on `2026-12-17T10:26:58Z`.

## Scenario 1: Patient Concierge Booking & Policy FAQ (Live `gpt-5-nano`)
- **FAQ Response (`x-correlation-id=c-c01a90f2`, `x-trace-id=fcb92e68962a4703b69b2dcf3f38d64c`):** Inpatient visiting hours are 16:00 to 19:00 daily. 
(Note: Outpatient clinics operate 08:00–20:00 Monday–Saturday, and the Emergency Department is open 24/7.)
- **Confirmed Booking (`concierge`):** Confirmed and booked slot SLOT-D-17-2 in Dermatology.

## Scenario 2: Walk-In Consultation, Lab & Pharmacy
- **Checked In:** `APT-95B51F` -> Encounter `ENC-F95D9B` -> Lab `RES-756FD8` (abnormal=`True`) -> Dispense `dispensed` (`amount=8.0`).

## Scenario 3: Critical Lab Value Escalation
- **Critical Result:** `RES-6D440C` (`K=6.8`), Agent Alert: `[CRITICAL LAB ALERT] Serum Potassium = 6.8 mEq/L. Doctor notified; patient explanation draft awaits doctor approval.`, Approval Audit Recorded: `True`.

## Scenario 4: Admission, Discharge Chain & Billing
- **Admission:** `ADM-82AB4F` -> Discharged (`discharged`) -> Chain `['clinical_docs', 'billing_insurance', 'notification']` -> Invoice `INV-634BAF` (`total=200.0`).

## Scenario 5: Surge Brief & Parallel Fan-Out
- **Brief:** [Operations Brief] Bed occupancy=85% (sh.beds.occupancy_ratio), OPD wait=28m (sh.opd.wait_ms). SURGE WARNING: High occupancy & OPD wait. (`citations=['metric:sh.beds.occupancy_ratio', 'metric:sh.opd.wait_ms']`)
