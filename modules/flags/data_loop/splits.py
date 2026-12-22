"""Which scam template belongs to which split. Fixed in advance; a template never crosses splits.

The final-test templates are locked: nothing in the improvement loop reads them.
"""
CASE_SPLIT = {  # 10 case templates, 10 cases each: 6 development, 2 validation, 2 final test
    "police_digital_arrest": "dev", "police_blackmail": "dev", "bank_kyc": "dev", "amazon_parcel": "dev",
    "relative_emergency": "dev", "upi_refund": "dev",
    "aadhaar": "val", "job_offer": "val",
    "lottery": "test", "olx_marketplace": "test",
}
ITEM_SPLIT = {  # the labelled open-data items, by their source template
    "ysangam:police_digital_arrest": "dev", "ysangam:police_blackmail": "dev", "ysangam:bank_kyc": "dev",
    "ysangam:amazon": "dev", "ysangam:relative": "dev", "ysangam:none": "dev", "bolewara:english-benign": "dev",
    "ysangam:aadhaar": "val", "bolewara:english-scam": "val",
    "ysangam:lottery": "test", "bolewara:hinglish-scam": "test", "bolewara:hinglish-benign": "test",
}
