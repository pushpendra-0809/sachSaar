"""The fixed numbers, in one place. They are the team's judgement, chosen before any result was looked at.

They are NOT a validated risk model. Change them here, raise RULESET, and the queue changes for every case alike.
"""
from __future__ import annotations

from typing import NamedTuple

from modules.triage.models import Category as C
from modules.triage.models import Domain, Priority

RULESET = "triage-1"

WEIGHTS = {"impact": 0.30, "urgency": 0.25, "evidence_strength": 0.20, "corroboration": 0.15, "dependency": 0.10}
P1_FROM, P2_FROM = 80, 50
RAISE_IMPACT, RAISE_URGENCY = 90, 80  # both this high: check it first even when the evidence is still thin
RECHECKS_PER_OBSERVATION, RECHECKS_PER_CASE = 1, 10
CORROBORATION = {1: 20, 2: 60, 3: 100}  # by number of independent files; 3 stands for three or more
DEPENDENCY = {0: 0, 1: 50, 2: 100}      # by number of other findings about the same records; 2 stands for two or more
LARGE_SUM, SMALL_SUM = 100_000, 1_000   # rupees
LARGE_SUM_ADDS, SMALL_SUM_TAKES = 10, 15
NEAR_HOURS = 24                         # how far around a finding the recheck looks for the same amount or UPI ID

FORENSIC, INCIDENT = Domain.FORENSIC, Domain.INCIDENT


class Rule(NamedTuple):
    title: str
    domains: tuple[Domain, ...]
    category: C
    impact: int
    urgency: int
    why: str     # why it has this impact
    action: str  # what a person should look at. Never an accusation, and never something the system does by itself


RULES: dict[str, Rule] = {
    # ---- findings of modules/flags
    "otp_then_debit": Rule("OTP shared, then money left", (INCIDENT, FORENSIC), C.INCIDENT_INDICATOR, 95, 95,
                           "a one-time code was passed on and money left soon after",
                           "Open both records. Then ask the bank whether this OTP approved this payment."),
    "upi_id": Rule("Paid to a different UPI ID", (FORENSIC, INCIDENT), C.CONTRADICTION, 90, 85,
                   "the money went to an ID other than the one given",
                   "Compare the two UPI IDs letter by letter in the originals. Then ask the bank or payment app who holds the paid one."),
    "location": Rule("Card used in another city", (FORENSIC, INCIDENT), C.CONTRADICTION, 80, 80,
                     "someone else may have used the card",
                     "Open both records. Then ask the bank where the card was used, and whether the card was present."),
    "amount": Rule("Amount said and amount paid differ", (FORENSIC,), C.CONTRADICTION, 75, 70,
                   "the sum that left the account is not the sum that was stated",
                   "Compare the message with the bank SMS. Then check the account statement for that time."),
    "sender_id": Rule("Bank message from an unknown sender", (INCIDENT,), C.INCIDENT_INDICATOR, 70, 75,
                      "it may be a look-alike message meant to get a payment or a code",
                      "Compare the sender ID with the bank's own list. Check what the message asked for and whether anyone acted on it."),
    "file_dates": Rule("File changed before it was created", (FORENSIC,), C.TIMELINE_ANOMALY, 60, 40,
                       "the file's dates cannot both be right, so the file may have been copied or altered",
                       "Get the original file or device and compare its dates. Copying alone can cause this."),
    "asleep_but_active": Rule("Said to be asleep, but active", (FORENSIC, INCIDENT), C.CONTRADICTION, 55, 45,
                              "someone else may have had the phone",
                              "Open the records from that night. Ask who had the phone."),
    "call_time": Rule("Call time does not match the log", (FORENSIC,), C.TIMELINE_ANOMALY, 50, 40,
                      "the stated time of a call is not in the call log",
                      "Compare the statement with the call log. Ask about calls made from other numbers or apps."),
    "llm_contradiction": Rule("Possible contradiction suggested by a language model", (FORENSIC,), C.CONTRADICTION, 50, 40,
                              "a language model suggested that two records disagree",
                              "Read both records in full before relying on this."),
    "repeated_sms": Rule("Same SMS more than once", (FORENSIC,), C.DUPLICATE, 35, 30,
                         "one payment could be counted twice",
                         "Compare the reference numbers. Count it once unless the bank confirms two payments."),
    "missing_timestamp": Rule("Record without a usable time", (FORENSIC,), C.EVIDENCE_GAP, 30, 25,
                              "the record cannot be placed on the timeline",
                              "Look for the time in the original export or on the device."),
    "cdr_imsi_change": Rule("SIM IMSI changed on the same line", (INCIDENT, FORENSIC), C.INCIDENT_INDICATOR, 85, 85,
                            "a different SIM IMSI was logged for the same mobile number, which can indicate a SIM swap",
                            "Open both CDR rows. Then check with the telecom operator whether a SIM replacement was authorised."),
    "cdr_imei_change": Rule("Device IMEI changed on the same line", (FORENSIC, INCIDENT), C.TIMELINE_ANOMALY, 75, 70,
                            "the SIM was logged in a different handset between consecutive CDR entries",
                            "Compare the two IMEIs and timestamps in the CDR. Ask who held each handset at those times."),
    "cdr_impossible_travel": Rule("Cell towers too far apart for the elapsed time", (FORENSIC,), C.TIMELINE_ANOMALY, 70, 65,
                                  "consecutive tower coordinates imply faster travel than ordinary movement",
                                  "Verify both cell-tower coordinates with the operator and check for VoWiFi or roaming routing."),
    "cdr_overlapping_calls": Rule("Overlapping voice calls on the same line", (FORENSIC,), C.TIMELINE_ANOMALY, 55, 45,
                                  "two voice calls are logged as active at the same time on one line",
                                  "Inspect both CDR rows for call waiting, conferencing, switch clock skew, or export duplication."),
    "cdr_duplicate_record": Rule("Same CDR entry logged more than once", (FORENSIC,), C.DUPLICATE, 35, 30,
                                 "one call or SMS could be counted twice in timeline analysis",
                                 "Compare both rows in the original CDR export and confirm with the operator whether it is a duplicate."),
    # ---- found by the Observer itself
    "file_changed": Rule("Stored file no longer matches its fingerprint", (FORENSIC,), C.INTEGRITY_WARNING, 100, 100,
                         "nothing taken from this file can be relied on until it is explained",
                         "Stop using this file. Compare it with the original source and find out when it changed."),
    "file_not_read": Rule("Evidence that was not read", (FORENSIC,), C.EVIDENCE_GAP, 50, 50,
                          "whatever this file says is missing from the timeline",
                          "Open or listen to the file by hand, or add what is missing and process the case again."),
}
UNKNOWN = Rule("Finding of a new kind", (FORENSIC,), C.CONTRADICTION, 50, 50, "this rule is not in the triage table yet",
               "Open the records and decide by hand.")


def priority_of(score: float) -> Priority:
    return Priority.P1 if score >= P1_FROM else Priority.P2 if score >= P2_FROM else Priority.P3


def as_dict() -> dict:
    """For the audit record: exactly what was used."""
    return {"ruleset": RULESET, "weights": WEIGHTS, "p1_from": P1_FROM, "p2_from": P2_FROM,
            "raise_to_p1": {"impact": RAISE_IMPACT, "urgency": RAISE_URGENCY},
            "rechecks": {"per_observation": RECHECKS_PER_OBSERVATION, "per_case": RECHECKS_PER_CASE},
            "corroboration": {str(k): v for k, v in CORROBORATION.items()}, "dependency": {str(k): v for k, v in DEPENDENCY.items()},
            "sums": {"large": LARGE_SUM, "adds": LARGE_SUM_ADDS, "small": SMALL_SUM, "takes": SMALL_SUM_TAKES}, "near_hours": NEAR_HOURS,
            "rules": {k: {"impact": r.impact, "urgency": r.urgency, "domains": [d.value for d in r.domains]} for k, r in RULES.items()}}
