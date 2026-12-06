"""One-off: add a 'title' column to data/raw/manifest.csv (document metadata)."""
import csv

TITLES = {
    "FAQ-GEN-002": "Customer FAQ",
    "POL-LEND-001": "Consumer Loan Policy (personal loans)",
    "POL-LEND-002": "Auto Loan Policy",
    "POL-LEND-003": "Home Equity Line of Credit (HELOC) Policy",
    "POL-LEND-004": "Credit Card Underwriting Policy",
    "POL-LEND-005": "Small Business Term Loan Policy",
    "POL-DEP-001": "Overdraft and Returned Item Policy",
    "MEMO-TRES-031": "Internal Memo - Savings Rate Change",
    "PROC-COMP-007": "AML Transaction Monitoring Procedure",
    "REG-OCC-RL": "OCC Comptroller's Handbook - Retail Lending",
    "REG-FFIEC-CDD": "FFIEC BSA/AML Manual - Customer Due Diligence",
    "REG-OCC-CC": "OCC Comptroller's Handbook - Credit Card Lending",
    "REG-OCC-RRE": "OCC Comptroller's Handbook - Residential Real Estate Lending",
    "REG-OCC-DS": "OCC Consumer Compliance - Depository Services",
    "REG-OCC-EFTA": "Interagency Consumer Laws - Electronic Fund Transfer Act (EFTA)",
    "REG-OCC-FCRA": "OCC Consumer Compliance - Fair Credit Reporting Act (FCRA)",
    "REG-OCC-PRIV": "OCC Consumer Compliance - Privacy of Consumer Financial Information",
    "REG-OCC-IL": "OCC Comptroller's Handbook - Installment Lending",
    "REG-OCC-DRC": "OCC Comptroller's Handbook - Deposit-Related Credit",
    "REG-OCC-FL": "OCC Comptroller's Handbook - Fair Lending",
    "REG-OCC-RCR": "OCC Comptroller's Handbook - Rating Credit Risk",
    "CMP-CFPB-CS": "CFPB Consumer Complaints - Checking and Savings",
    "TXN-2026-10": "Deposit Account Transactions - October 2026",
}
PREFIX = {"STMT-": "Monthly Account Statement", "APP-LA-": "Loan Application"}


def title_for(doc_id):
    if doc_id in TITLES:
        return TITLES[doc_id]
    for prefix, title in PREFIX.items():
        if doc_id.startswith(prefix):
            return title
    raise KeyError(f"no title for {doc_id}")     # fail loudly, never guess


path = "data/raw/manifest.csv"
with open(path) as f:
    rows = list(csv.DictReader(f))
fields = list(rows[0].keys()) + (["title"] if "title" not in rows[0] else [])
for r in rows:
    r["title"] = title_for(r["doc_id"])
with open(path, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=fields)
    w.writeheader()
    w.writerows(rows)
print(f"titled {len(rows)} rows")