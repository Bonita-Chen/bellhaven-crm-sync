"""Generate the synthetic demo dataset (website.json, crm_accounts.json, crm_contacts.json).

Everything here is invented for demos and tests: names, addresses, phones, IDs, people and amounts. It is not
the assessment data. Each scenario below exercises one rule; tests/test_synthetic.py asserts the outcome.

    python bellhaven_sync/demo_data/build_demo_data.py
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent
BH, OAK, SUM, RIV = "DEMO-P-BH", "DEMO-P-OAK", "DEMO-P-SUM", "DEMO-P-RIV"
PARENTS = {BH: "Bellhaven Senior Living (Parent Account)", OAK: "Oakridge Care Partners (Parent Account)",
           SUM: "Summit Lane Health (Parent Account)", RIV: "Riverway Living (Parent Account)"}
AL, MC, SN, IL = "Assisted Living", "Memory Care", "Skilled Nursing", "Independent Living"
W_AL, W_MS, W_SN = "Assisted Living", "Memory Support", "Short-Term Rehabilitation & Nursing"
SEED_TIME = "2026-01-01 00:00:00Z"

sites, accounts, contacts = [], [], []


def site(name, street, city, st, zip_, offerings, admin, phone, via="directory"):
    slug = "/communities/" + "".join(c if c.isalnum() else "-" for c in name.lower()).replace("--", "-").strip("-")
    sites.append({"slug": slug, "url": "/demo" + slug, "name": name, "street": street, "city": city, "state": st,
                  "zip": zip_, "offerings": offerings, "administrator": admin, "phone": phone, "complete": True,
                  "discovered_via": via})


def acct(aid, name, parent, street, city, st, zip_, care, phone, rev=0, ar=0, status="Active"):
    accounts.append({"account_id": aid, "name": name, "parent_id": parent or "", "parent_name": PARENTS.get(parent, ""),
                     "billing_street": street, "billing_city": city, "billing_state": st, "billing_zip": zip_,
                     "care_type": care, "status": status, "phone": phone, "lifetime_revenue": rev,
                     "outstanding_ar": ar, "chow_current_account": "", "duplicate_of_account": "", "note": "",
                     "created_by_candidate": False, "updated_at": SEED_TIME})


def contact(aid, name, title):
    contacts.append({"contact_id": f"DEMO-C-{len(contacts) + 1:02d}", "account_id": aid, "name": name, "title": title,
                     "email": "", "phone": "", "is_active": True, "created_by_candidate": False,
                     "updated_at": SEED_TIME})


for pid, pname in PARENTS.items():
    accounts.append({"account_id": pid, "name": pname, "parent_id": "", "parent_name": "", "billing_street": "",
                     "billing_city": "", "billing_state": "", "billing_zip": "", "care_type": "", "status": "Active",
                     "phone": "", "lifetime_revenue": 0, "outstanding_ar": 0, "chow_current_account": "",
                     "duplicate_of_account": "", "note": "", "created_by_candidate": False, "updated_at": SEED_TIME})

# S01 clean match (W/West, St/Street normalize); a contact is the website's administrator
site("Bellhaven of Oak Harbor", "215 W Water St", "Oak Harbor", "OH", "43449", [W_AL], "Joan Reyes", "(419) 555-1101")
acct("DEMO-ACC-01", "Bellhaven of Oak Harbor", BH, "215 West Water Street", "Oak Harbor", "OH", "43449", AL,
     "(419) 555-2101", rev=64000)
contact("DEMO-ACC-01", "Joan Reyes", "Administrator")
# S02 clean match (N/North)
site("Bellhaven of Bowling Green", "1020 N Main St", "Bowling Green", "OH", "43402", [W_SN], "Ravi Patel",
     "(419) 555-1102")
acct("DEMO-ACC-02", "Bellhaven of Bowling Green", BH, "1020 North Main Street", "Bowling Green", "OH", "43402", SN,
     "(419) 555-2102")
# S03 wrong parent, revenue but no unpaid balance -> re-parent directly
site("Bellhaven of Fremont", "1440 Hayes Ave", "Fremont", "OH", "43420", [W_SN], "Ellen Brandt", "(419) 555-1103")
acct("DEMO-ACC-03", "Bellhaven of Fremont", OAK, "1440 Hayes Avenue", "Fremont", "OH", "43420", SN,
     "(419) 555-2103", rev=42000, ar=0)
# S04 no parent; community linked only from the homepage -> re-parent
site("Bellhaven Meadows of Bryan", "820 E High St", "Bryan", "OH", "43506", [W_AL, W_MS], "Greg Holt",
     "(419) 555-1104", via="linked from / only")
acct("DEMO-ACC-04", "Bellhaven Meadows of Bryan", None, "820 East High Street", "Bryan", "OH", "43506", AL,
     "(419) 555-2104")
# S05 wrong parent, revenue AND unpaid balance -> CHOW (create new + link old)
site("Bellhaven of Norwalk", "300 Benedict Ave", "Norwalk", "OH", "44857", [W_SN], "Nina Ferris", "(419) 555-1105")
acct("DEMO-ACC-05", "Bellhaven of Norwalk", SUM, "300 Benedict Ave", "Norwalk", "OH", "44857", SN,
     "(419) 555-2105", rev=96000, ar=7400)
# S06 unpaid balance but no revenue history -> re-parent directly, flagged as unusual
site("Bellhaven of Galion", "455 Harding Way W", "Galion", "OH", "44833", [W_SN], "Omar Daley", "(419) 555-1106")
acct("DEMO-ACC-06", "Bellhaven of Galion", RIV, "455 Harding Way West", "Galion", "OH", "44833", SN,
     "(419) 555-2106", rev=0, ar=1200)
# S07 unreadable billing -> never moved; Needs Review hold
site("Bellhaven of Bucyrus", "1530 E Mansfield St", "Bucyrus", "OH", "44820", [W_AL], "Lena Moss", "(419) 555-1107")
acct("DEMO-ACC-07", "Bellhaven of Bucyrus", SUM, "1530 E Mansfield St", "Bucyrus", "OH", "44820", AL,
     "(419) 555-2107", rev=51000, ar=None)
# S08 outdated name at the same address (rebrand)
site("Bellhaven Willow Glen", "77 Willow Glen Dr", "Wapakoneta", "OH", "45895", [W_MS], "Ana Ruiz", "(419) 555-1108")
acct("DEMO-ACC-08", "Willow Glen Retirement Home", BH, "77 Willow Glen Drive", "Wapakoneta", "OH", "45895", MC,
     "(419) 555-2108")
# S09 name formatting only
site("Bellhaven Rehabilitation & Nursing of Sidney", "1200 Fair Rd", "Sidney", "OH", "45365", [W_SN], "Tom Kerr",
     "(937) 555-1109")
acct("DEMO-ACC-09", "Bellhaven Rehab and Nursing of Sidney", BH, "1200 Fair Road", "Sidney", "OH", "45365", SN,
     "(937) 555-2109")
# S10 ZIP typo (transposed digits)
site("Bellhaven of Urbana", "940 Scioto St", "Urbana", "OH", "43078", [W_AL], "Rita Vance", "(937) 555-1110")
acct("DEMO-ACC-10", "Bellhaven of Urbana", BH, "940 Scioto Street", "Urbana", "OH", "43087", AL, "(937) 555-1110")
# S11 PO Box street: matched on name + phone + city/ZIP, street corrected
site("Bellhaven of Van Wert", "1175 Ervin Rd", "Van Wert", "OH", "45891", [W_SN], "Carl Young", "(419) 555-1111")
acct("DEMO-ACC-11", "Bellhaven of Van Wert", BH, "PO Box 212", "Van Wert", "OH", "45891", SN, "(419) 555-1111")
# S12 duplicate: old-owner copy without billing history
site("Bellhaven Gardens of Delphos", "601 Elida Ave", "Delphos", "OH", "45833", [W_AL], "Ivy Chen", "(419) 555-1112")
acct("DEMO-ACC-12A", "Bellhaven Gardens of Delphos", BH, "601 Elida Ave", "Delphos", "OH", "45833", AL,
     "(419) 555-2112")
acct("DEMO-ACC-12B", "Riverway Gardens of Delphos", RIV, "601 Elida Avenue", "Delphos", "OH", "45833", AL,
     "(419) 555-2212")
# S13 duplicate where the website administrator's contact decides which record is kept
site("Bellhaven of Greenville", "5100 Sebring Warner Rd", "Greenville", "OH", "45331", [W_SN], "Martin Osei",
     "(937) 555-1113")
acct("DEMO-ACC-13A", "Bellhaven of Greenville", BH, "5100 Sebring Warner Road", "Greenville", "OH", "45331", SN,
     "(937) 555-2113")
acct("DEMO-ACC-13B", "Bellhaven of Greenville", BH, "5100 Sebring-Warner Rd", "Greenville", "OH", "45331", SN,
     "(937) 555-2213")
contact("DEMO-ACC-13A", "Dana Whitt", "Admissions Director")
contact("DEMO-ACC-13B", "Martin Osei", "Administrator")
# S14 revenue history wins: old-owner record (revenue, no AR) is kept and re-parented; empty Bellhaven copy retired
site("Bellhaven of Piqua", "1840 W High St", "Piqua", "OH", "45356", [W_AL], "Sara Lund", "(937) 555-1114")
acct("DEMO-ACC-14A", "Bellhaven of Piqua", BH, "1840 W High St", "Piqua", "OH", "45356", AL, "(937) 555-2114")
acct("DEMO-ACC-14B", "Oakridge Piqua Commons", OAK, "1840 West High Street", "Piqua", "OH", "45356", AL,
     "(937) 555-2214", rev=30000, ar=0)
# S15 current Bellhaven account exists; old-owner record has revenue AND AR -> CHOW link, no third account
site("Bellhaven of Troy", "512 Crestview Dr", "Troy", "OH", "45373", [W_SN], "Paul Iverson", "(937) 555-1115")
acct("DEMO-ACC-15A", "Bellhaven of Troy", BH, "512 Crestview Drive", "Troy", "OH", "45373", SN, "(937) 555-2115")
acct("DEMO-ACC-15B", "Summit Lane Troy", SUM, "512 Crestview Dr", "Troy", "OH", "45373", SN, "(937) 555-2215",
     rev=55000, ar=3100)
# S16 three records, three owners, nothing distinguishes them (tie broken by name similarity)
site("Bellhaven of Xenia", "60 Country Club Dr", "Xenia", "OH", "45385", [W_SN], "Kim Abbott", "(937) 555-1116")
acct("DEMO-ACC-16A", "Xenia Care Centre", OAK, "60 Country Club Dr", "Xenia", "OH", "45385", SN, "(937) 555-2116")
acct("DEMO-ACC-16B", "Xenia Nursing & Rehabilitation", None, "60 Country Club Dr", "Xenia", "OH", "45385", SN,
     "(937) 555-2216")
acct("DEMO-ACC-16C", "Xenia Senior Campus", SUM, "60 Country Club Drive", "Xenia", "OH", "45385", SN,
     "(937) 555-2316")
# S17 new facility, nothing similar anywhere
site("Bellhaven of Wauseon", "303 W Elm St", "Wauseon", "OH", "43567", [W_AL], "Beth Lowe", "(419) 555-1117")
# S18 same name, different state: must NOT match
site("Cedar Bluff Manor", "710 Glenwood Ave", "Napoleon", "OH", "43545", [W_AL], "Jon Petrie", "(419) 555-1118")
acct("DEMO-ACC-18", "Cedar Bluff Manor", OAK, "4100 Overland Rd", "Boise", "ID", "83705", AL, "(208) 555-2118")
# S19 same city, similar name, different street and phone: must NOT match
site("Bellhaven at Lakeview Commons", "2400 Industrial Pkwy", "Marysville", "OH", "43040", [W_AL], "Lisa Hart",
     "(937) 555-1119")
acct("DEMO-ACC-19", "Lakeview Commons Senior Living", RIV, "118 Main St", "Marysville", "OH", "43040", AL,
     "(937) 555-2119")
# S20 name contained in another town's name (Lexington vs New Lexington): new account + near-miss shown
site("Bellhaven of Lexington", "3100 Tates Creek Rd", "Lexington", "KY", "40502", [W_SN], "Dee Mott", "(859) 555-1120")
site("Bellhaven of New Lexington", "300 N Main St", "New Lexington", "OH", "43764", [W_SN], "Ed Pryor",
     "(740) 555-1121")
acct("DEMO-ACC-20", "Bellhaven of New Lexington", BH, "300 North Main Street", "New Lexington", "OH", "43764", SN,
     "(740) 555-2121")
# S21 gone from the website, sold (new owner's record at same address), revenue AND AR -> CHOW link only
acct("DEMO-ACC-21A", "Bellhaven of Kenton", BH, "1125 E Columbus St", "Kenton", "OH", "43326", AL, "(419) 555-2122",
     rev=88000, ar=4100)
acct("DEMO-ACC-21B", "Summit Lane Kenton", SUM, "1125 East Columbus Street", "Kenton", "OH", "43326", AL,
     "(419) 555-2222")
contact("DEMO-ACC-21A", "Paula Grant", "Business Office Manager")
# S22 gone from the website, sold, no billing to protect -> duplicate of the new owner's record
acct("DEMO-ACC-22A", "Bellhaven of Ada", BH, "400 N Gilbert St", "Ada", "OH", "45810", SN, "(419) 555-2123")
acct("DEMO-ACC-22B", "Riverway Ada", RIV, "400 North Gilbert Street", "Ada", "OH", "45810", SN, "(419) 555-2223")
# S23 gone from the website, no new owner known -> Needs Review
acct("DEMO-ACC-23", "Bellhaven of Coshocton", BH, "1460 Orange St", "Coshocton", "OH", "43812", AL, "(740) 555-2124")
# S24 gone from the website but already Needs Review -> nothing new; S25 already Inactive -> nothing
acct("DEMO-ACC-24", "Bellhaven of Cadiz", BH, "88 Market St", "Cadiz", "OH", "43907", AL, "(740) 555-2125",
     status="Needs Review")
acct("DEMO-ACC-25", "Bellhaven of Bellevue", BH, "21 Monroe St", "Bellevue", "OH", "44811", SN, "(419) 555-2126",
     status="Inactive")
# S26 care type differs from the website's offering
site("Bellhaven of St. Marys", "1100 Indiana Ave", "St. Marys", "OH", "45885", [W_MS], "Gus Ward", "(419) 555-1127")
acct("DEMO-ACC-26", "Bellhaven of St. Marys", BH, "1100 Indiana Avenue", "St. Marys", "OH", "45885", IL,
     "(419) 555-2127")
# S27 listed on the website but Inactive in the CRM -> set Active
site("Bellhaven of Minster", "275 S Hanover St", "Minster", "OH", "45865", [W_AL], "Mae Fox", "(419) 555-1128")
acct("DEMO-ACC-27", "Bellhaven of Minster", BH, "275 South Hanover Street", "Minster", "OH", "45865", AL,
     "(419) 555-2128", status="Inactive")
# Unrelated accounts under other operators (noise the matcher must ignore)
acct("DEMO-ACC-30", "Riverway of Fostoria", RIV, "905 N Countyline St", "Fostoria", "OH", "44830", AL, "(419) 555-2130")
acct("DEMO-ACC-31", "Oakridge Commons", OAK, "77 Lake Rd", "Toledo", "OH", "43615", IL, "(419) 555-2131", rev=12000)
acct("DEMO-ACC-32", "Summit Lane Lima", SUM, "1200 Bellefontaine Ave", "Lima", "OH", "45804", SN, "(419) 555-2132")
acct("DEMO-ACC-33", "Harbor Point Living", None, "50 Harbor Dr", "Huron", "OH", "44839", IL, "(419) 555-2133")

if __name__ == "__main__":
    for name, data in (("website.json", sites), ("crm_accounts.json", accounts), ("crm_contacts.json", contacts)):
        (OUT / name).write_text(json.dumps(data, indent=1))
    print(f"wrote {len(sites)} communities, {len(accounts)} accounts, {len(contacts)} contacts to {OUT}")
