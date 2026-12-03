import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple


# Prefixes banks & payment processors prepend to raw merchant strings
NOISE_PREFIX_RE = re.compile(
    r"^(?:"
    r"TST\*\s*|SQ\s*\*\s*|SP\s+\*?\s*|PP\*\s*|PAYPAL\s*\*\s*|"
    r"APLPAY\s+|APPLE\.COM/BILL\s*|"
    r"RECURRING\s+PAYMENT\s+AUTHORIZED\s+ON\s+\d{2}/\d{2}\s+|"
    r"PURCHASE\s+AUTHORIZED\s+ON\s+\d{2}/\d{2}\s+|"
    r"DEBIT\s+CARD\s+PURCHASE\s+|POS\s+DEBIT\s+|"
    r"DEPOSIT\s+ACH\s+|ACH\s+(?:HOLD|DEBIT|CREDIT|WEB)\s+|"
    r"CHECKCARD\s+\d*\s*|PMNT\s+SENT\s+\d{4}\s+"
    r")+",
    re.IGNORECASE,
)

# Trailing store numbers, terminal IDs, bank ACH tags, state codes, and reference hashes
NOISE_SUFFIX_RE = re.compile(
    r"(?:"
    r"\s+TYPE:\s*.*$|"
    r"\s+DES:\s*.*$|"
    r"\s+INDN:\s*.*$|"
    r"\s+CO\s+ID:\s*.*$|"
    r"\s+ID:\s*\S+.*$|"
    r"\s+CONF#\s*\S+.*$|"
    r"\s+CONFIRMATION#.*$|"
    r"\s+AUTO\s+TRSFR.*$|"
    r"\s+LOAN\s+PAYMENT\s+ON\s+\d{2}/\d{2}.*$|"
    r"\s+ON\s+\d{2}/\d{2}(?:\s+VIA\s+WEB)?.*$|"
    r"\s+VIA\s+WEB.*$|"
    r"\s+X{3,}[A-Z0-9]+.*$|"
    r"\s+#\s*\d+.*$|"
    r"\s+STORE\s*#?\d+.*$|"
    r"\s+WHSE\s*#?\d+.*$|"
    r"\s+\d{3}-\d{3}-?\d{4}.*$|"
    r"\s+\d{6,}.*$|"
    r"\s+[A-Z]{2}\s*\d{5}(?:-\d{4})?$|"
    r"\s+RECURRING$"
    r")",
    re.IGNORECASE,
)

_TRAILING_STATE_RE = re.compile(
    r"\s+(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)$",
    re.IGNORECASE,
)

_FINGERPRINT_STOPWORDS = {
    "ach", "hold", "debit", "credit", "payment", "pmnt", "pmt", "autopay", "auto",
    "recurring", "online", "web", "ppd", "trsfr", "transfer", "xfer", "deposit",
    "scheduled", "purchase", "authorized", "checkcard", "pos", "sent", "via",
    "on", "to", "from", "for", "the", "and", "inc", "llc", "com", "www", "co",
    "conf", "confirmation", "act", "des", "indn", "id", "card", "bank",
}

_MASK_PATTERNS = (
    re.compile(r"\bACCT\s*#?\s*(\d{4})\b", re.IGNORECASE),
    re.compile(r"\bBRK\s*#?\s*(\d{4})\b", re.IGNORECASE),
    re.compile(r"(?:CHECKING|SAVINGS|ACCOUNT|CARD)?\s*X{3,}(\d{4})\b", re.IGNORECASE),
    re.compile(r"\*+(\d{4})\b", re.IGNORECASE),
    re.compile(r"\bENDING\s+IN\s+(\d{4})\b", re.IGNORECASE),
)

_TRANSFER_KEYWORD_RE = re.compile(
    r"\b(?:TRANSFER|TRSFR|XFER|PAYMENT|PMT|AUTOPAY|ONLINE\s+PMT|CREDIT\s+CARD|ACCT|BRK)\b",
    re.IGNORECASE,
)

_GENERIC_NAMES = {
    "unknown",
    "unknown merchant",
    "payment",
    "transfer",
    "credit card payment",
    "deposit",
    "credit card / account transfer",
}


# Built-in Merchant Knowledge Base:
# (regex_pattern, clean_merchant_name, group_hint, subcategory_hint, brand_badge, brand_color)
KNOWN_MERCHANTS: List[Tuple[str, str, str, str, str, str]] = [
    # Groceries
    (r"TRADER\s*JOE", "Trader Joe's", "Food", "Groceries", "TJ", "#c2410c"),
    (r"WHOLE\s*F(?:OO)?DS", "Whole Foods Market", "Food", "Groceries", "WF", "#15803d"),
    (r"COSTCO\s*(?:WHSE|WHOLESALE)", "Costco Wholesale", "Food", "Groceries", "CO", "#1d4ed8"),
    (r"SAFEWAY", "Safeway", "Food", "Groceries", "SW", "#dc2626"),
    (r"KROGER", "Kroger", "Food", "Groceries", "KR", "#1e40af"),
    (r"PUBLIX", "Publix", "Food", "Groceries", "PB", "#16a34a"),
    (r"ALDI\b", "Aldi", "Food", "Groceries", "AL", "#0284c7"),
    (r"SPROUTS", "Sprouts Farmers Market", "Food", "Groceries", "SF", "#15803d"),
    (r"WEGMANS", "Wegmans", "Food", "Groceries", "WG", "#b45309"),
    (r"SHOP\s*RITE", "ShopRite", "Food", "Groceries", "SR", "#15803d"),
    (r"STOP\s*&\s*SHOP", "Stop & Shop", "Food", "Groceries", "SS", "#16a34a"),
    (r"ACME\s*MARKET", "Acme Markets", "Food", "Groceries", "AM", "#dc2626"),
    (r"H-?E-?B\b", "H-E-B", "Food", "Groceries", "HEB", "#dc2626"),
    (r"INSTACART", "Instacart", "Food", "Groceries", "IC", "#16a34a"),
    # Coffee & Cafes
    (r"STARBUCKS", "Starbucks", "Food", "Coffee & Cafes", "SB", "#047857"),
    (r"BLUE\s*BOTTLE", "Blue Bottle Coffee", "Food", "Coffee & Cafes", "BB", "#0284c7"),
    (r"PEET'?S\s*COFFEE", "Peet's Coffee", "Food", "Coffee & Cafes", "PC", "#78350f"),
    (r"DUNKIN", "Dunkin'", "Food", "Coffee & Cafes", "DN", "#ea580c"),
    (r"VERVE\s*COFFEE", "Verve Coffee", "Food", "Coffee & Cafes", "VC", "#b45309"),
    (r"PHILZ\s*COFFEE", "Philz Coffee", "Food", "Coffee & Cafes", "PZ", "#065f46"),
    (r"DUTCH\s*BROS", "Dutch Bros", "Food", "Coffee & Cafes", "DB", "#1d4ed8"),
    # Restaurants, Fast Food & Delivery
    (r"WENDY'?S", "Wendy's", "Food", "Restaurants", "WN", "#dc2626"),
    (r"MCDONALD'?S", "McDonald's", "Food", "Restaurants", "MD", "#eab308"),
    (r"BURGER\s*KING", "Burger King", "Food", "Restaurants", "BK", "#ea580c"),
    (r"TACO\s*BELL", "Taco Bell", "Food", "Restaurants", "TB", "#7c3aed"),
    (r"SUBWAY\b", "Subway", "Food", "Restaurants", "SB", "#16a34a"),
    (r"FIVE\s*GUYS", "Five Guys", "Food", "Restaurants", "5G", "#dc2626"),
    (r"IN-?N-?OUT", "In-N-Out Burger", "Food", "Restaurants", "IO", "#dc2626"),
    (r"JERSEY\s*MIKE'?S", "Jersey Mike's", "Food", "Restaurants", "JM", "#1d4ed8"),
    (r"DOMINO'?S", "Domino's", "Food", "Restaurants", "DM", "#0284c7"),
    (r"PIZZA\s*HUT|PAPA\s*JOHN'?S", "Pizza", "Food", "Restaurants", "PZ", "#dc2626"),
    (r"PANDA\s*EXPRESS", "Panda Express", "Food", "Restaurants", "PE", "#dc2626"),
    (r"POPEYES|KFC\b|RAISING\s*CANE'?S", "Chicken Restaurant", "Food", "Restaurants", "CK", "#ea580c"),
    (r"JIMMY\s*JOHN'?S|FIREHOUSE\s*SUBS", "Sandwich Shop", "Food", "Restaurants", "JJ", "#dc2626"),
    (r"CULVER'?S|ARBY'?S|SONIC\s*DRIVE", "Fast Food", "Food", "Restaurants", "FF", "#0284c7"),
    (r"CHIPOTLE", "Chipotle", "Food", "Restaurants", "CM", "#991b1b"),
    (r"SWEETGREEN", "Sweetgreen", "Food", "Restaurants", "SG", "#15803d"),
    (r"CHICK-?FIL-?A", "Chick-fil-A", "Food", "Restaurants", "CF", "#dc2626"),
    (r"PANERA", "Panera Bread", "Food", "Restaurants", "PB", "#65a30d"),
    (r"SHAKE\s*SHACK", "Shake Shack", "Food", "Restaurants", "SS", "#16a34a"),
    (r"DOORDASH", "DoorDash", "Food", "Restaurants", "DD", "#ef4444"),
    (r"UBER\s*\*?\s*EATS", "Uber Eats", "Food", "Restaurants", "UE", "#16a34a"),
    (r"GRUBHUB", "Grubhub", "Food", "Restaurants", "GH", "#ea580c"),
    (r"OSTERIA\s*BELLA", "Osteria Bella", "Food", "Restaurants", "OB", "#b45309"),
    # Entertainment, Tech & Streaming
    (r"NETFLIX", "Netflix", "Entertainment", "Streaming & Subscriptions", "N", "#dc2626"),
    (r"SPOTIFY", "Spotify", "Entertainment", "Streaming & Subscriptions", "S", "#16a34a"),
    (r"HULU", "Hulu", "Entertainment", "Streaming & Subscriptions", "HU", "#10b981"),
    (r"DISNEY\s*PLUS|DISNEY\+", "Disney+", "Entertainment", "Streaming & Subscriptions", "D+", "#0284c7"),
    (r"YOUTUBE\s*(?:TV|PREMIUM)", "YouTube", "Entertainment", "Streaming & Subscriptions", "YT", "#dc2626"),
    (r"CLOUDFLARE", "Cloudflare", "Shopping", "Electronics", "CF", "#ea580c"),
    (r"GOOGLE\s*\*\s*CLOUD", "Google Cloud", "Shopping", "Electronics", "GC", "#2563eb"),
    (r"HBO|MAX\.COM", "Max", "Entertainment", "Streaming & Subscriptions", "MX", "#2563eb"),
    (r"NYTIMES|NEW\s*YORK\s*TIMES", "New York Times", "Entertainment", "Streaming & Subscriptions", "NY", "#334155"),
    (r"ALAMO\s*DRAFTHOUSE", "Alamo Drafthouse Cinema", "Entertainment", "Movies, Concerts & Events", "AD", "#d97706"),
    (r"AMC\s*THEAT", "AMC Theatres", "Entertainment", "Movies, Concerts & Events", "AMC", "#dc2626"),
    (r"TICKETMASTER", "Ticketmaster", "Entertainment", "Movies, Concerts & Events", "TM", "#0284c7"),
    (r"STEAM\s*GAMES|STEAMPOWERED", "Steam", "Entertainment", "Hobbies & Games", "ST", "#1e293b"),
    # Auto & Transport
    (r"SHELL\s*OIL|SHELL\s*SERVICE", "Shell", "Auto & Transport", "Gas & EV Charging", "SH", "#eab308"),
    (r"CHEVRON", "Chevron", "Auto & Transport", "Gas & EV Charging", "CV", "#0284c7"),
    (r"EXXON|MOBIL\b", "ExxonMobil", "Auto & Transport", "Gas & EV Charging", "EX", "#dc2626"),
    (r"COSTCO\s*GAS", "Costco Gas", "Auto & Transport", "Gas & EV Charging", "CG", "#dc2626"),
    (r"TESLA\s*SUPERCHARG", "Tesla Supercharger", "Auto & Transport", "Gas & EV Charging", "TS", "#dc2626"),
    (r"ELECTRIFY\s*AMERICA|CHARGEPOINT", "EV Charging", "Auto & Transport", "Gas & EV Charging", "EV", "#16a34a"),
    (r"GEICO", "GEICO Auto Insurance", "Auto & Transport", "Auto Insurance", "GE", "#1d4ed8"),
    (r"PROGRESSIVE\s*INS", "Progressive Insurance", "Auto & Transport", "Auto Insurance", "PR", "#0284c7"),
    (r"STATE\s*FARM", "State Farm", "Auto & Transport", "Auto Insurance", "SF", "#dc2626"),
    (r"UBER\b(?!\s*\*?\s*EATS)", "Uber", "Auto & Transport", "Taxi & Ride Shares", "UB", "#334155"),
    (r"LYFT\b", "Lyft", "Auto & Transport", "Taxi & Ride Shares", "LY", "#db2777"),
    (r"WAYMO", "Waymo", "Auto & Transport", "Taxi & Ride Shares", "WY", "#059669"),
    (r"E-?Z\s*PASS|EZPASS", "E-ZPass", "Auto & Transport", "Parking & Tolls", "EZ", "#1d4ed8"),
    (r"FASTRAK", "FasTrak", "Auto & Transport", "Parking & Tolls", "FT", "#0ea5e9"),
    (r"PARKMOBILE", "ParkMobile", "Auto & Transport", "Parking & Tolls", "PM", "#0ea5e9"),
    # Housing & Utilities
    (r"ROCKET\s*MTG|MORTGAGE", "Home Mortgage", "Housing", "Mortgage & Rent", "HM", "#0f766e"),
    (r"PSEG|PSE&G", "PSE&G", "Bills", "Electricity", "PS", "#ea580c"),
    (r"PACIFIC\s*GAS|PG&E|CITY\s*ELECTRIC|CON\s*ED|DUKE\s*ENERGY", "Electric & Gas Utility", "Housing", "Utilities", "⚡", "#d97706"),
    (r"OPTIMUM", "Optimum", "Bills", "Internet & Cable", "OP", "#0284c7"),
    (r"XFINITY|COMCAST", "Comcast", "Bills", "Internet & Cable", "CM", "#0284c7"),
    (r"T-?MOBILE", "T-Mobile", "Bills", "Phone", "TM", "#db2777"),
    (r"VERIZON(?:\s*FIOS|\s*WIRELESS)?", "Verizon", "Bills", "Internet", "VZ", "#dc2626"),
    (r"AT&T\s*FIBER|ATT\*BILL|GOOGLE\s*FIBER", "Internet & Phone", "Bills", "Internet & Phone", "🌐", "#0284c7"),
    (r"HOME\s*DEPOT", "The Home Depot", "Housing", "Home Maintenance & Supplies", "HD", "#ea580c"),
    (r"LOWE'?S", "Lowe's", "Housing", "Home Maintenance & Supplies", "LW", "#1d4ed8"),
    (r"ACE\s*HARDWARE", "Ace Hardware", "Housing", "Home Maintenance & Supplies", "AH", "#dc2626"),
    (r"IKEA\b", "IKEA", "Shopping & Household", "Electronics & Home Goods", "IK", "#0284c7"),
    # Shopping, Pets & Retail
    (r"AMZN|AMAZON(?:\.COM|\s*MKT)", "Amazon", "Shopping & Household", "Household Essentials", "AZ", "#d97706"),
    (r"TARGET\b", "Target", "Shopping & Household", "Household Essentials", "TG", "#dc2626"),
    (r"WAL-?MART|WM\s*SUPERCENTER", "Walmart", "Shopping & Household", "Household Essentials", "WM", "#0284c7"),
    (r"BEST\s*BUY", "Best Buy", "Shopping & Household", "Electronics & Home Goods", "BB", "#1d4ed8"),
    (r"APPLE\s*STORE", "Apple Store", "Shopping & Household", "Electronics & Home Goods", "AP", "#334155"),
    (r"REI\b|NORDSTROM|LULULEMON|NIKE\b", "Apparel & Gear", "Shopping & Household", "Clothing & Gear", "CL", "#0f766e"),
    (r"ROVER\.COM", "Rover", "Pets", "Rover", "RV", "#16a34a"),
    (r"CHEWY", "Chewy", "Pets", "Supplies", "CW", "#1d4ed8"),
    (r"PETCO\b", "Petco", "Pets", "Supplies", "PC", "#0284c7"),
    (r"PETSMART", "PetSmart", "Pets", "Supplies", "PS", "#dc2626"),
    # Health & Wellness
    (r"CVS\b", "CVS Pharmacy", "Health & Wellness", "Pharmacy", "CV", "#dc2626"),
    (r"WALGREENS", "Walgreens", "Health & Wellness", "Pharmacy", "WG", "#dc2626"),
    (r"RITE\s*AID", "Rite Aid", "Health & Wellness", "Pharmacy", "RA", "#0284c7"),
    (r"KAISER|ONE\s*MEDICAL|DENTAL|OPTOMETR", "Medical & Dental", "Health & Wellness", "Medical, Dental & Pharmacy", "MD", "#0d9488"),
    (r"EQUINOX|PELOTON|ORANGETHEORY|BOULDERING\s*GYM|CLIMBING\s*GYM|FITNESS", "Fitness & Gym", "Health & Wellness", "Fitness & Gym", "GY", "#0d9488"),
    # Travel
    (r"UNITED\s*AIR|UNITED\s*\d{6,}|UA\s*INFLT", "United Airlines", "Travel & Lifestyle", "Airfare", "UA", "#1d4ed8"),
    (r"DELTA\s*AIR|SOUTHWEST\s*AIR|AMERICAN\s*AIR|ALASKA\s*AIR", "Airline Flights", "Travel & Lifestyle", "Flights & Lodging", "✈️", "#0284c7"),
    (r"AIRBNB|MARRIOTT|HILTON|HYATT", "Lodging & Hotels", "Travel & Lifestyle", "Flights & Lodging", "🏨", "#0f766e"),
    # Income
    (r"PAYROLL|DIR\s*DEP|DIRECT\s*DEP|GUSTO|ADP\s*WAGE|WORKDAY", "Paycheck Direct Deposit", "Income", "Paycheck & Salary", "💵", "#10b981"),
    (r"DIVIDEND|INTEREST\s*PAID|APY\s*INTEREST", "Interest & Dividends", "Income", "Interest & Dividends", "📈", "#10b981"),
    # Transfers
    (r"AUTOPAY|AUTOMATIC\s*PAYMENT|CREDIT\s*CRD\s*PMT|EPAYMENT|ONLINE\s*TRANSFER|XFER", "Credit Card / Account Transfer", "Transfers & Ignored", "Credit Card Payment", "⇄", "#64748b"),
]

# Generic fallback keyword heuristics when merchant isn't a known national brand
KEYWORD_CATEGORY_FALLBACKS: List[Tuple[str, str, str]] = [
    (r"\b(?:COFFEE|CAFE|ESPRESSO|ROASTERS|BAKERY)\b", "Food", "Coffee & Cafes"),
    (r"\b(?:GROCERY|SUPERMARKET|PRODUCE|MARKET|BUTCHER)\b", "Food", "Groceries"),
    (r"\b(?:RESTAURANT|BISTRO|PIZZA|SUSHI|TAQUERIA|BURGER|GRILL|KITCHEN|DINER|RAMEN|THAI|BBQ|BAR\s*&\s*GRILL)\b", "Food", "Restaurants"),
    (r"\b(?:GAS|FUEL|PETRO|CHARGING)\b", "Auto & Transport", "Gas & EV Charging"),
    (r"\b(?:PARKING|GARAGE|TRANSIT|METRO|TOLL)\b", "Auto & Transport", "Parking, Tolls & Transit"),
    (r"\b(?:CINEMA|MOVIE|THEATER|CONCERT|MUSEUM|BOWLING)\b", "Entertainment", "Movies, Concerts & Events"),
    (r"\b(?:ELECTRIC|WATER\s*UTIL|SEWER|TRASH|GARBAGE|GAS\s*UTIL)\b", "Housing", "Utilities (Electric, Water, Gas)"),
    (r"\b(?:HARDWARE|PLUMBING|LUMBER|NURSERY|GARDEN)\b", "Housing", "Home Maintenance & Supplies"),
    (r"\b(?:PHARMACY|CLINIC|MEDICAL|DOCTOR|HOSPITAL|DENTAL|VISION)\b", "Health & Wellness", "Medical, Dental & Pharmacy"),
    (r"\b(?:GYM|YOGA|PILATES|FITNESS|CROSSFIT)\b", "Health & Wellness", "Fitness & Gym"),
    (r"\b(?:HOTEL|RESORT|AIRLINES|FLIGHT)\b", "Travel & Lifestyle", "Flights & Lodging"),
]


# ---------------------------------------------------------------------------
# Full Plaid Personal Finance Category (PFC v1 & PFC v2) -> Sol Category Hints
# ---------------------------------------------------------------------------
_H_RESTAURANTS = (("food", "dining"), ("restaurants & bars", "restaurants", "dining", "fast food"))
_H_COFFEE = (("food", "dining"), ("coffee & cafes", "coffee", "restaurants & bars", "restaurants"))
_H_GROCERIES = (("food", "dining"), ("groceries", "grocery", "supermarket"))
_H_GAS = (("auto", "transport"), ("gas", "gas & ev charging", "fuel"))
_H_PARKING = (("auto", "transport"), ("parking & tolls", "parking, tolls & transit", "parking", "tolls"))
_H_RIDESHARE = (("auto", "transport"), ("taxi & ride shares", "ride share", "parking, tolls & transit", "public transit"))
_H_TRANSIT = (("auto", "transport"), ("public transit", "parking, tolls & transit", "transit"))
_H_AUTO_MAINT = (("auto", "transport"), ("auto maintenance", "auto payment & service", "auto service"))
_H_AUTO_PAY = (("auto", "transport"), ("auto payment", "auto payment & service"))
_H_AUTO_INS = (("auto", "transport"), ("auto insurance", "insurance"))
_H_AIRFARE = (("travel", "lifestyle"), ("airfare", "flights & lodging", "flights"))
_H_HOTEL = (("travel", "lifestyle"), ("hotel", "flights & lodging", "lodging"))
_H_RENTAL_CAR = (("travel", "lifestyle", "auto"), ("rental car", "flights & lodging"))
_H_ENTERTAINMENT = (("travel", "entertainment", "lifestyle"), ("entertainment & recreation", "movies, concerts & events", "streaming & subscriptions", "entertainment"))
_H_GAMING = (("shopping", "entertainment"), ("gaming", "hobbies & games", "entertainment & recreation"))
_H_SHOPPING = (("shopping", "household"), ("shopping", "household essentials", "merchandise"))
_H_CLOTHING = (("shopping", "household"), ("clothing", "clothing & gear", "apparel", "shopping"))
_H_ELECTRONICS = (("shopping", "household"), ("electronics and software", "electronics & home goods", "electronics", "shopping"))
_H_FURNITURE = (("shopping", "housing", "household"), ("furniture & housewares", "home supplies", "electronics & home goods", "shopping"))
_H_PETS = (("pets", "travel"), ("supplies", "pets & family", "pet"))
_H_VET = (("pets", "travel"), ("vet", "pets & family", "supplies"))
_H_PHARMACY = (("health", "wellness"), ("pharmacy", "medical, dental & pharmacy", "medical"))
_H_MEDICAL = (("health", "wellness"), ("medical", "medical, dental & pharmacy"))
_H_DENTIST = (("health", "wellness"), ("dentist", "dental", "medical, dental & pharmacy", "medical"))
_H_EYECARE = (("health", "wellness"), ("eyecare", "vision", "medical, dental & pharmacy", "medical"))
_H_FITNESS = (("health", "wellness"), ("fitness", "fitness & gym", "gym"))
_H_PERSONAL_CARE = (("health", "wellness"), ("personal care", "beauty", "hair"))
_H_HOME_IMPROV = (("housing",), ("home improvement", "home maintenance & supplies", "home supplies"))
_H_HOME_SERVICES = (("housing",), ("home services", "home maintenance & supplies", "home improvement"))
_H_MORTGAGE = (("housing",), ("mortgage", "mortgage & rent"))
_H_RENT = (("housing",), ("rent", "mortgage & rent"))
_H_ELECTRIC = (("bills", "utilities", "housing"), ("electricity", "utilities", "utilities (electric, water, gas)"))
_H_WATER = (("bills", "utilities", "housing"), ("water", "utilities", "utilities (electric, water, gas)"))
_H_INTERNET = (("bills", "utilities", "housing"), ("internet & cable", "internet & phone", "internet", "utilities"))
_H_PHONE = (("bills", "utilities", "housing"), ("phone", "internet & phone", "wireless", "utilities"))
_H_UTILITIES = (("bills", "utilities", "housing"), ("utilities", "utilities (electric, water, gas)", "electricity"))
_H_HOME_INS = (("housing",), ("home insurance", "insurance"))
_H_FIN_FEES = (("financial",), ("financial fees", "bank fees", "fees"))
_H_TAXES = (("financial",), ("taxes", "tax"))
_H_CASH_ATM = (("financial",), ("cash & atm", "atm", "cash"))
_H_PAYCHECK = (("income",), ("paychecks", "paycheck & salary", "salary", "income"))
_H_INTEREST = (("income",), ("interest", "interest & dividends", "dividends"))
_H_TAX_REFUND = (("income",), ("tax refund", "other income"))
_H_UNEMPLOYMENT = (("income",), ("unemployment", "other income"))
_H_OTHER_INCOME = (("income",), ("other income", "paychecks", "income"))
_H_CC_PAYMENT = (("transfer",), ("credit card payment", "transfer", "account transfer"))
_H_TRANSFER = (("transfer",), ("transfer", "account transfer", "credit card payment"))

PLAID_PFC_DETAILED_HINTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "INCOME_WAGES": _H_PAYCHECK,
    "INCOME_SALARY": _H_PAYCHECK,
    "INCOME_GIG_ECONOMY": _H_PAYCHECK,
    "INCOME_CONTRACTOR": _H_PAYCHECK,
    "INCOME_DIVIDENDS": _H_INTEREST,
    "INCOME_INTEREST_EARNED": _H_INTEREST,
    "INCOME_RETIREMENT_PENSION": _H_OTHER_INCOME,
    "INCOME_TAX_REFUND": _H_TAX_REFUND,
    "INCOME_UNEMPLOYMENT": _H_UNEMPLOYMENT,
    "INCOME_CHILD_SUPPORT": _H_OTHER_INCOME,
    "INCOME_SOCIAL_SECURITY": _H_OTHER_INCOME,
    "INCOME_MILITARY": _H_PAYCHECK,
    "INCOME_GOVERNMENT_BENEFITS": _H_OTHER_INCOME,
    "INCOME_OTHER_INCOME": _H_OTHER_INCOME,
    "INCOME_OTHER": _H_OTHER_INCOME,
    "FOOD_AND_DRINK_RESTAURANT": _H_RESTAURANTS,
    "FOOD_AND_DRINK_FAST_FOOD": _H_RESTAURANTS,
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": _H_RESTAURANTS,
    "FOOD_AND_DRINK_COFFEE": _H_COFFEE,
    "FOOD_AND_DRINK_GROCERIES": _H_GROCERIES,
    "FOOD_AND_DRINK_VENDING_MACHINES": _H_RESTAURANTS,
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": _H_RESTAURANTS,
    "TRANSPORTATION_GAS": _H_GAS,
    "TRANSPORTATION_PARKING": _H_PARKING,
    "TRANSPORTATION_TOLLS": _H_PARKING,
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": _H_RIDESHARE,
    "TRANSPORTATION_PUBLIC_TRANSIT": _H_TRANSIT,
    "TRANSPORTATION_BIKES_AND_SCOOTERS": _H_TRANSIT,
    "TRANSPORTATION_OTHER_TRANSPORTATION": _H_PARKING,
    "TRAVEL_FLIGHTS": _H_AIRFARE,
    "TRAVEL_LODGING": _H_HOTEL,
    "TRAVEL_RENTAL_CARS": _H_RENTAL_CAR,
    "TRAVEL_OTHER_TRAVEL": _H_ENTERTAINMENT,
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": _H_ENTERTAINMENT,
    "ENTERTAINMENT_MUSIC_AND_AUDIO": _H_ENTERTAINMENT,
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": _H_ENTERTAINMENT,
    "ENTERTAINMENT_TV_AND_MOVIES": _H_ENTERTAINMENT,
    "ENTERTAINMENT_VIDEO_GAMES": _H_GAMING,
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": _H_ENTERTAINMENT,
    "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS": _H_SHOPPING,
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": _H_CLOTHING,
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_ELECTRONICS": _H_ELECTRONICS,
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_OFFICE_SUPPLIES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_PET_SUPPLIES": _H_PETS,
    "GENERAL_MERCHANDISE_SPORTING_GOODS": _H_SHOPPING,
    "GENERAL_MERCHANDISE_SUPERSTORES": _H_SHOPPING,
    "GENERAL_MERCHANDISE_TOBACCO_AND_VAPE": _H_SHOPPING,
    "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE": _H_SHOPPING,
    "HOME_IMPROVEMENT_FURNITURE": _H_FURNITURE,
    "HOME_IMPROVEMENT_HARDWARE": _H_HOME_IMPROV,
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": _H_HOME_IMPROV,
    "HOME_IMPROVEMENT_SECURITY": _H_HOME_SERVICES,
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": _H_HOME_IMPROV,
    "MEDICAL_DENTAL_CARE": _H_DENTIST,
    "MEDICAL_EYE_CARE": _H_EYECARE,
    "MEDICAL_NURSING_CARE": _H_MEDICAL,
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": _H_PHARMACY,
    "MEDICAL_PRIMARY_CARE": _H_MEDICAL,
    "MEDICAL_VETERINARY_SERVICES": _H_VET,
    "MEDICAL_OTHER_MEDICAL": _H_MEDICAL,
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": _H_FITNESS,
    "PERSONAL_CARE_HAIR_AND_BEAUTY": _H_PERSONAL_CARE,
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": _H_PERSONAL_CARE,
    "PERSONAL_CARE_OTHER_PERSONAL_CARE": _H_PERSONAL_CARE,
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING": _H_FIN_FEES,
    "GENERAL_SERVICES_AUTOMOTIVE": _H_AUTO_MAINT,
    "GENERAL_SERVICES_CHILDCARE": _H_PERSONAL_CARE,
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL": _H_FIN_FEES,
    "GENERAL_SERVICES_EDUCATION": _H_SHOPPING,
    "GENERAL_SERVICES_INSURANCE": _H_HOME_INS,
    "GENERAL_SERVICES_POSTAGE_AND_SHIPPING": _H_SHOPPING,
    "GENERAL_SERVICES_STORAGE": _H_HOME_SERVICES,
    "GENERAL_SERVICES_OTHER_GENERAL_SERVICES": _H_HOME_SERVICES,
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": _H_ELECTRIC,
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": _H_INTERNET,
    "RENT_AND_UTILITIES_RENT": _H_RENT,
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": _H_WATER,
    "RENT_AND_UTILITIES_TELEPHONE": _H_PHONE,
    "RENT_AND_UTILITIES_WATER": _H_WATER,
    "RENT_AND_UTILITIES_OTHER_UTILITIES": _H_UTILITIES,
    "LOAN_PAYMENTS_CAR_PAYMENT": _H_AUTO_PAY,
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": _H_CC_PAYMENT,
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": _H_MORTGAGE,
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": _H_FIN_FEES,
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": _H_FIN_FEES,
    "LOAN_PAYMENTS_OTHER_PAYMENT": _H_FIN_FEES,
    "BANK_FEES_ATM_FEES": _H_FIN_FEES,
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": _H_FIN_FEES,
    "BANK_FEES_INSUFFICIENT_FUNDS": _H_FIN_FEES,
    "BANK_FEES_INTEREST_CHARGE": _H_FIN_FEES,
    "BANK_FEES_LATE_FEES": _H_FIN_FEES,
    "BANK_FEES_OVERDRAFT_FEES": _H_FIN_FEES,
    "BANK_FEES_OTHER_BANK_FEES": _H_FIN_FEES,
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": _H_SHOPPING,
    "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES": _H_TAXES,
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": _H_TAXES,
    "GOVERNMENT_AND_NON_PROFIT_OTHER_GOVERNMENT_AND_NON_PROFIT": _H_TAXES,
    "TRANSFER_IN_CASH_ADVANCES_AND_LOANS": _H_TRANSFER,
    "TRANSFER_IN_DEPOSIT": _H_TRANSFER,
    "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS": _H_TRANSFER,
    "TRANSFER_IN_SAVINGS": _H_TRANSFER,
    "TRANSFER_IN_ACCOUNT_TRANSFER": _H_TRANSFER,
    "TRANSFER_IN_WIRE": _H_TRANSFER,
    "TRANSFER_IN_CRYPTO": _H_TRANSFER,
    "TRANSFER_IN_OTHER_TRANSFER_IN": _H_TRANSFER,
    "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS": _H_TRANSFER,
    "TRANSFER_OUT_SAVINGS": _H_TRANSFER,
    "TRANSFER_OUT_WITHDRAWAL": _H_CASH_ATM,
    "TRANSFER_OUT_ACCOUNT_TRANSFER": _H_TRANSFER,
    "TRANSFER_OUT_WIRE": _H_TRANSFER,
    "TRANSFER_OUT_CRYPTO": _H_TRANSFER,
    "TRANSFER_OUT_OTHER_TRANSFER_OUT": _H_TRANSFER,
}

PLAID_PFC_PRIMARY_HINTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "INCOME": _H_OTHER_INCOME,
    "FOOD_AND_DRINK": _H_RESTAURANTS,
    "TRANSPORTATION": _H_PARKING,
    "TRAVEL": _H_HOTEL,
    "ENTERTAINMENT": _H_ENTERTAINMENT,
    "GENERAL_MERCHANDISE": _H_SHOPPING,
    "HOME_IMPROVEMENT": _H_HOME_IMPROV,
    "MEDICAL": _H_MEDICAL,
    "PERSONAL_CARE": _H_PERSONAL_CARE,
    "GENERAL_SERVICES": _H_HOME_SERVICES,
    "RENT_AND_UTILITIES": _H_UTILITIES,
    "LOAN_PAYMENTS": _H_FIN_FEES,
    "BANK_FEES": _H_FIN_FEES,
    "GOVERNMENT_AND_NON_PROFIT": _H_TAXES,
    "TRANSFER_IN": _H_TRANSFER,
    "TRANSFER_OUT": _H_TRANSFER,
}


def _match_known_merchant_entry(
    raw: str, amount: Optional[float] = None
) -> Optional[Tuple[str, str, str, str, str, str]]:
    text = (raw or "").strip()
    if not text:
        return None
    for entry in KNOWN_MERCHANTS:
        pattern, clean_name, grp_hint, _, _, _ = entry
        if re.search(pattern, text, re.IGNORECASE):
            # Never label a positive United Airlines deposit/reimbursement as Airfare
            if clean_name == "United Airlines" and amount is not None and amount > 0:
                continue
            # Never auto-label small outflow reimbursements/purchases as Paychecks
            if grp_hint == "Income" and amount is not None and amount < 0:
                continue
            return entry
    return None


def _title_case_merchant(text: str) -> str:
    if not text:
        return text
    if text.isupper() or text.islower():
        titled = text.title()
        titled = re.sub(r"'S\b", "'s", titled)
        return titled
    return text


def clean_raw_merchant_string(raw: str, amount: Optional[float] = None) -> str:
    """Normalizes noisy ACH, debit, Zelle, Cash App, and POS bank descriptions."""
    text = (raw or "").strip()
    if not text:
        return "Unknown Merchant"

    # Special Google * formats (before NOISE_PREFIX_RE splits on Google *)
    m_google = re.match(r"^GOOGLE\s*\*\s*([A-Z0-9._-]+)", text, re.IGNORECASE)
    if m_google:
        sub = m_google.group(1).strip().lower()
        if "cloud" in sub:
            return "Google Cloud"
        if "youtube" in sub:
            return "YouTube"
        if "play" in sub or "app" in sub:
            return "Google Play"
        return "Google"

    # Clean Zelle person-to-person strings while preserving recipient/sender name
    m_zelle = re.match(
        r"^ZELLE\s+(?:SCHEDULED\s+)?(?:PAYMENT|TRANSFER)\s+(TO|FROM)\s+([^;]+?)(?:\s+FOR\s+.*|\s+CONF#.*|;.*|$)",
        text,
        re.IGNORECASE,
    )
    if m_zelle:
        direction = m_zelle.group(1).lower()
        person = _title_case_merchant(re.sub(r"\s{2,}", " ", m_zelle.group(2)).strip())
        if person:
            return f"Zelle {direction} {person}"

    # Clean Cash App strings
    m_cashapp = re.match(
        r"^(?:PMNT\s+SENT\s+\d{4}\s+)?CASH\s+APP\*([^*]+)(?:\*.*|$)",
        text,
        re.IGNORECASE,
    )
    if m_cashapp:
        who = _title_case_merchant(m_cashapp.group(1).strip())
        if who:
            return f"Cash App — {who}"

    # 1. Check canonical brand table
    known = _match_known_merchant_entry(text, amount=amount)
    if known:
        return known[1]

    # 2. Strip bank & ACH prefixes and trailing store IDs/dates/refs
    cleaned = NOISE_PREFIX_RE.sub("", text).strip()
    for _ in range(3):
        next_cleaned = NOISE_SUFFIX_RE.sub("", cleaned).strip()
        next_cleaned = _TRAILING_STATE_RE.sub("", next_cleaned).strip()
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned

    cleaned = re.sub(r"[;:\-]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    if not cleaned:
        cleaned = text

    return _title_case_merchant(cleaned)


def normalize_merchant_fingerprint(text: Optional[str]) -> str:
    """
    Produces a stable, lowercase token fingerprint after stripping bank ACH/POS noise
    and banking stopwords, e.g.:
      'ACH HOLD SOMERSET REGAL B AUTO TRSFR ON 12/01' -> 'somerset regal'
      'WENDYS #4812 EDISON NJ' -> 'wendys edison'
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    stripped = NOISE_PREFIX_RE.sub("", raw).strip()
    for _ in range(3):
        next_s = NOISE_SUFFIX_RE.sub("", stripped).strip()
        next_s = _TRAILING_STATE_RE.sub("", next_s).strip()
        if next_s == stripped:
            break
        stripped = next_s
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9]+", stripped.lower())
        if len(tok) >= 2 and not tok.isdigit() and tok not in _FINGERPRINT_STOPWORDS
    ]
    if not tokens:
        tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]+", raw.lower())
            if len(tok) >= 2 and not tok.isdigit() and tok not in _FINGERPRINT_STOPWORDS
        ]
    return " ".join(tokens)


def resolve_merchant_brand(merchant_text: str) -> Dict[str, str]:
    text = (merchant_text or "").strip()
    for pattern, clean_name, _, _, badge, color in KNOWN_MERCHANTS:
        if re.search(pattern, text, re.IGNORECASE):
            return {"clean_name": clean_name, "badge": badge, "color": color}

    words = [w for w in re.split(r"[\s&\-/]+", text) if w and w[0].isalnum()]
    if len(words) >= 2:
        badge = (words[0][0] + words[1][0]).upper()
    elif words:
        badge = words[0][:2].upper()
    else:
        badge = "TX"

    palette = ["#ea580c", "#0284c7", "#0d9488", "#d97706", "#2563eb", "#059669", "#dc2626"]
    idx = sum(ord(ch) for ch in text.lower()) % len(palette)
    return {"clean_name": clean_raw_merchant_string(text), "badge": badge, "color": palette[idx]}


def build_learned_merchant_map(conn: sqlite3.Connection) -> Dict[str, str]:
    """
    Learns consistent custom merchant renames (fingerprint -> clean name) from the
    user's historical transactions (requires >= 2 occurrences and >= 70% agreement).
    """
    try:
        rows = conn.execute(
            """
            SELECT merchant_raw, merchant_clean
            FROM transactions
            WHERE COALESCE(is_split_parent, 0) = 0
              AND is_hidden = 0
              AND COALESCE(TRIM(merchant_clean), '') != ''
              AND LOWER(TRIM(merchant_clean)) != LOWER(TRIM(COALESCE(merchant_raw, '')))
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    counts: Dict[str, Counter] = defaultdict(Counter)
    display_case: Dict[Tuple[str, str], str] = {}
    for r in rows:
        clean_name = (r["merchant_clean"] or "").strip()
        if not clean_name or clean_name.lower() in _GENERIC_NAMES:
            continue
        fp = normalize_merchant_fingerprint(r["merchant_raw"] or clean_name)
        if not fp:
            continue
        norm_clean = clean_name.lower()
        counts[fp][norm_clean] += 1
        display_case[(fp, norm_clean)] = clean_name

    learned: Dict[str, str] = {}
    for fp, counter in counts.items():
        total = sum(counter.values())
        top_norm, top_cnt = counter.most_common(1)[0]
        if top_cnt >= 2 and total > 0 and (top_cnt / total) >= 0.7:
            learned[fp] = display_case[(fp, top_norm)]
    return learned


def lookup_learned_merchant_name(
    conn: sqlite3.Connection,
    merchant_raw: str,
    learned_map: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    fp = normalize_merchant_fingerprint(merchant_raw)
    if not fp:
        return None
    mapping = learned_map if learned_map is not None else build_learned_merchant_map(conn)
    return mapping.get(fp)


def detect_internal_transfer_account(
    conn: sqlite3.Connection,
    tx: Dict[str, Any],
    open_accounts: Optional[List[Dict[str, Any]]] = None,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Detects internal transfers / card payments from embedded 4-digit account masks
    in `merchant_raw` (e.g. `Online Scheduled Payment To Acct# 8623`,
    `Online Banking Transfer From Brk 1385`, `Requested transfer ... XXXXXX3145`).
    Only fires when a single open Sol account (different from `tx["account_id"]`)
    uniquely matches those 4 mask digits.
    """
    raw = (tx.get("merchant_raw") or "").strip()
    if not raw or not _TRANSFER_KEYWORD_RE.search(raw):
        return None

    found_masks: List[str] = []
    for pat in _MASK_PATTERNS:
        for m in pat.finditer(raw):
            d4 = m.group(1)
            if d4 not in found_masks:
                found_masks.append(d4)
    if not found_masks:
        return None

    if open_accounts is None:
        open_accounts = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, account_type, mask FROM accounts WHERE COALESCE(is_closed, 0) = 0"
            ).fetchall()
        ]

    src_acct_id = int(tx["account_id"]) if tx.get("account_id") is not None else None
    matched_accts: List[Dict[str, Any]] = []
    for acct in open_accounts:
        if src_acct_id is not None and int(acct["id"]) == src_acct_id:
            continue
        amask = (acct.get("mask") or "").strip()[-4:]
        if len(amask) == 4 and amask in found_masks:
            matched_accts.append(acct)

    if len(matched_accts) != 1:
        return None

    target = matched_accts[0]
    target_id = int(target["id"])
    target_type = (target.get("account_type") or "").lower()
    target_name = (target.get("name") or "").strip()
    target_mask = (target.get("mask") or "").strip()[-4:]
    amt = float(tx.get("amount") or 0.0)

    if target_type == "credit" and amt < 0:
        clean_label = f"Payment to {target_name}"
    elif amt < 0:
        clean_label = f"Transfer to {target_name}"
    else:
        clean_label = f"Transfer from {target_name}"
    if target_mask and f"··{target_mask}" not in clean_label:
        clean_label = f"{clean_label} ··{target_mask}"

    if cat_lookup is None:
        cat_lookup = [
            dict(r)
            for r in conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        ]

    cat_id: Optional[int] = None
    if target_type == "credit":
        cat_id = _find_best_category(cat_lookup, ("transfer",), ("credit card payment", "transfer"))
    else:
        cat_id = _find_best_category(cat_lookup, ("transfer",), ("transfer", "account transfer", "credit card payment"))

    return {
        "is_transfer": 1,
        "transfer_account_id": target_id,
        "category_id": cat_id,
        "merchant_clean": clean_label,
    }


def _find_best_category(
    cat_lookup: List[Dict[str, Any]],
    group_hints: Tuple[str, ...],
    name_hints: Tuple[str, ...],
) -> Optional[int]:
    """
    Resolves (group_hints, name_hints) against the user's actual Sol categories.
    """
    if not cat_lookup:
        return None

    def _grp_matches(cat: Dict[str, Any]) -> bool:
        if not group_hints:
            return False
        g = (cat.get("group_name") or "").lower()
        return any(gh in g for gh in group_hints)

    for nh in name_hints:
        nl = nh.lower()
        for c in cat_lookup:
            if c["name"].lower() == nl and _grp_matches(c):
                return int(c["id"])

    for nh in name_hints:
        nl = nh.lower()
        for c in cat_lookup:
            if c["name"].lower() == nl:
                return int(c["id"])

    for nh in name_hints:
        tok = nh.lower().split()[0]
        if len(tok) < 3:
            continue
        for c in cat_lookup:
            if tok in c["name"].lower() and _grp_matches(c):
                return int(c["id"])

    for nh in name_hints:
        tok = nh.lower().split()[0]
        if len(tok) < 3:
            continue
        for c in cat_lookup:
            if tok in c["name"].lower():
                return int(c["id"])

    for gh in group_hints:
        for c in cat_lookup:
            if gh in (c.get("group_name") or "").lower():
                return int(c["id"])

    return None


def _pick_dominant_or_band_category(
    rows: Iterable[Tuple[int, float]],
    abs_amount: float,
    valid_ids: Dict[int, Dict[str, Any]],
    min_share: float = 0.60,
    min_total: int = 1,
    skip_transfer_bucket: bool = False,
) -> Optional[int]:
    by_cat: Dict[int, List[float]] = defaultdict(list)
    for cid, amt in rows:
        if cid not in valid_ids:
            continue
        if skip_transfer_bucket and (valid_ids[cid].get("budget_bucket") or "").lower() in ("transfer", "ignored"):
            continue
        by_cat[cid].append(abs(float(amt)))

    total = sum(len(v) for v in by_cat.values())
    if total < min_total or not by_cat:
        return None

    sorted_cats = sorted(by_cat.items(), key=lambda kv: len(kv[1]), reverse=True)
    top_cid, top_vals = sorted_cats[0]
    if (len(top_vals) / total) >= min_share:
        return top_cid

    # Amount-band disambiguation (e.g., Tesla $105 Auto Payment vs $14 Supercharging)
    if len(by_cat) >= 2 and abs_amount > 0:
        band_hits: List[int] = []
        for cid, vals in by_cat.items():
            if len(vals) < 1:
                continue
            lo = min(vals) * 0.80
            hi = max(vals) * 1.25
            if lo <= abs_amount <= hi:
                band_hits.append(cid)
        if len(band_hits) == 1:
            return band_hits[0]

    return None


def _guess_from_merchant_history(
    conn: sqlite3.Connection,
    merchant_raw: str,
    merchant_clean: str,
    amount: float,
    cat_lookup: List[Dict[str, Any]],
    account_id: Optional[int] = None,
    exclude_tx_id: Optional[int] = None,
    history_rows_cache: Optional[List[Dict[str, Any]]] = None,
) -> Optional[int]:
    """
    Learns from categorized transaction history in 5 passes:
      A. Same account + same merchant (handles same merchant used for Work on Card A vs Food on Card B)
      B. Exact merchant across all accounts (>= 60% dominance)
      C. Normalized token fingerprint across accounts (>= 70% dominance)
      D. Amount-band disambiguation when history splits cleanly by dollar size
      E. Small positive refund (< $250) inheriting that merchant's dominant expense category
    """
    norm_clean = (merchant_clean or "").strip().lower()
    norm_raw = (merchant_raw or "").strip().lower()
    if not norm_clean and not norm_raw:
        return None
    if norm_clean in _GENERIC_NAMES:
        return None

    excl_id = int(exclude_tx_id) if exclude_tx_id is not None else -1
    valid_ids = {int(c["id"]): c for c in cat_lookup}
    abs_amt = abs(float(amount))

    if history_rows_cache is not None:
        hist = [r for r in history_rows_cache if int(r["id"]) != excl_id]
    else:
        try:
            raw_rows = conn.execute(
                """
                SELECT id, account_id, merchant_raw, merchant_clean, amount, category_id
                FROM transactions
                WHERE id != ?
                  AND COALESCE(is_split_parent, 0) = 0
                  AND is_hidden = 0
                  AND category_id IS NOT NULL
                """,
                (excl_id,),
            ).fetchall()
            hist = []
            for r in raw_rows:
                d = dict(r)
                d["_fp_raw"] = normalize_merchant_fingerprint(d.get("merchant_raw"))
                d["_fp_clean"] = normalize_merchant_fingerprint(d.get("merchant_clean"))
                hist.append(d)
        except sqlite3.OperationalError:
            return None

    if not hist:
        return None

    in_fp = normalize_merchant_fingerprint(merchant_raw) or normalize_merchant_fingerprint(merchant_clean)
    same_sign = [
        r for r in hist
        if (amount < 0 and float(r["amount"]) < 0)
        or (amount > 0 and float(r["amount"]) > 0)
        or (amount == 0)
    ]

    def _is_exact_match(r: Dict[str, Any]) -> bool:
        rc = (r.get("merchant_clean") or "").strip().lower()
        rr = (r.get("merchant_raw") or "").strip().lower()
        return (bool(norm_clean) and rc == norm_clean) or (bool(norm_raw) and rr == norm_raw)

    def _is_fp_match(r: Dict[str, Any]) -> bool:
        if not in_fp:
            return False
        fp_r = r.get("_fp_raw") if "_fp_raw" in r else normalize_merchant_fingerprint(r.get("merchant_raw"))
        fp_c = r.get("_fp_clean") if "_fp_clean" in r else normalize_merchant_fingerprint(r.get("merchant_clean"))
        return in_fp == fp_r or in_fp == fp_c

    # Pass A: Same account + same merchant (exact or fingerprint)
    if account_id is not None:
        acct_matches = [
            (int(r["category_id"]), float(r["amount"]))
            for r in same_sign
            if int(r["account_id"]) == int(account_id) and (_is_exact_match(r) or _is_fp_match(r))
        ]
        pick = _pick_dominant_or_band_category(acct_matches, abs_amt, valid_ids, min_share=0.65, min_total=2)
        if pick is not None:
            return pick

    # Pass B: Exact merchant across accounts
    exact_matches = [
        (int(r["category_id"]), float(r["amount"]))
        for r in same_sign
        if _is_exact_match(r)
    ]
    pick = _pick_dominant_or_band_category(exact_matches, abs_amt, valid_ids, min_share=0.60, min_total=1)
    if pick is not None:
        return pick

    # Pass C & D: Normalized fingerprint across accounts (also covers amount bands)
    fp_matches = [
        (int(r["category_id"]), float(r["amount"]))
        for r in same_sign
        if _is_fp_match(r)
    ]
    pick = _pick_dominant_or_band_category(fp_matches, abs_amt, valid_ids, min_share=0.70, min_total=1)
    if pick is not None:
        return pick

    # Pass E: Small positive refund (< $250) inherits dominant expense category for same merchant
    if 0 < amount < 250:
        expense_matches = [
            (int(r["category_id"]), float(r["amount"]))
            for r in hist
            if float(r["amount"]) < 0 and (_is_exact_match(r) or _is_fp_match(r))
        ]
        pick = _pick_dominant_or_band_category(
            expense_matches,
            abs_amt,
            valid_ids,
            min_share=0.70,
            min_total=1,
            skip_transfer_bucket=True,
        )
        if pick is not None:
            return pick

    return None


def _guess_from_plaid_pfc(
    raw_payload: Any,
    amount: float,
    cat_lookup: List[Dict[str, Any]],
) -> Optional[int]:
    if not raw_payload:
        return None
    payload = raw_payload
    if isinstance(raw_payload, str):
        s = raw_payload.strip()
        if not s or not s.startswith("{"):
            return None
        try:
            payload = json.loads(s)
        except Exception:
            return None
    if not isinstance(payload, dict):
        return None

    pfc = payload.get("personal_finance_category")
    if not isinstance(pfc, dict):
        return None

    detailed = str(pfc.get("detailed") or "").strip().upper()
    primary = str(pfc.get("primary") or "").strip().upper()

    if primary == "INCOME" and amount < 0:
        return None

    hints = PLAID_PFC_DETAILED_HINTS.get(detailed) or PLAID_PFC_PRIMARY_HINTS.get(primary)
    if not hints:
        return None

    return _find_best_category(cat_lookup, hints[0], hints[1])


def smart_guess_category_id(
    conn: sqlite3.Connection,
    merchant_raw: str,
    merchant_clean: str,
    amount: float,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
    raw_payload: Any = None,
    account_id: Optional[int] = None,
    exclude_tx_id: Optional[int] = None,
    history_rows_cache: Optional[List[Dict[str, Any]]] = None,
) -> Optional[int]:
    """
    Multi-tier auto-categorizer when NO user rule, bill, or mask-transfer matched:
      1. Account-aware, fuzzy, amount-band & refund-smart Past Merchant History
      2. Plaid `personal_finance_category` (PFC v1 & v2)
      3. Built-in KNOWN_MERCHANTS & KEYWORD_CATEGORY_FALLBACKS
      4. Large positive inflow fallback to Income (>= $250)
    """
    if cat_lookup is None:
        rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        cat_lookup = [dict(r) for r in rows]

    if not cat_lookup:
        return None

    hist_cat = _guess_from_merchant_history(
        conn,
        merchant_raw=merchant_raw,
        merchant_clean=merchant_clean,
        amount=amount,
        cat_lookup=cat_lookup,
        account_id=account_id,
        exclude_tx_id=exclude_tx_id,
        history_rows_cache=history_rows_cache,
    )
    if hist_cat is not None:
        return hist_cat

    pfc_cat = _guess_from_plaid_pfc(raw_payload, amount=amount, cat_lookup=cat_lookup)
    if pfc_cat is not None:
        return pfc_cat

    combined = f"{merchant_raw or ''} {merchant_clean or ''}".strip()
    if combined:
        known = _match_known_merchant_entry(combined, amount=amount)
        if known:
            _, _, grp_hint, sub_hint, _, _ = known
            matched = _find_best_category(cat_lookup, (grp_hint.lower().split()[0],), (sub_hint,))
            if matched is not None:
                return matched

        for pattern, grp_hint, sub_hint in KEYWORD_CATEGORY_FALLBACKS:
            if re.search(pattern, combined, re.IGNORECASE):
                matched = _find_best_category(cat_lookup, (grp_hint.lower().split()[0],), (sub_hint,))
                if matched is not None:
                    return matched

    return None


def _circular_day_std(days: List[int]) -> float:
    """Computes standard deviation of days-of-month on a 30.44-day circle to handle month-end wrap (e.g. 30 vs 1)."""
    if len(days) <= 1:
        return 0.0
    angles = [2.0 * math.pi * ((d - 1) / 30.44) for d in days]
    sin_mean = sum(math.sin(a) for a in angles) / len(angles)
    cos_mean = sum(math.cos(a) for a in angles) / len(angles)
    r = math.hypot(sin_mean, cos_mean)
    if r <= 0:
        return 15.0
    r = min(1.0, r)
    # Circular std scaled back into days
    circ_var = max(0.0, -2.0 * math.log(max(1e-9, r)))
    return math.sqrt(circ_var) * (30.44 / (2.0 * math.pi))


def _median(vals: List[float]) -> float:
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return (float(s[mid - 1]) + float(s[mid])) / 2.0


def discover_recurring_suggestions(
    conn: sqlite3.Connection,
    lookback_days: int = 180,
    today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """
    $0 Auto-Recurring Discovery Engine:
    Finds genuine unlinked recurring bills, subscriptions, and paychecks from the last 180 days,
    filtering out irregular repeat visits (fast food), threshold auto-reloads (E-ZPass),
    same-day multi-swipes (MTA/transit), and passive savings interest.
    """
    ref_day = today or date.today()
    cutoff_iso = (ref_day - timedelta(days=lookback_days)).isoformat()

    dismissed_raw = ""
    try:
        row_s = conn.execute("SELECT value FROM app_settings WHERE key = 'dismissed_recurring_suggestions'").fetchone()
        dismissed_raw = str(row_s["value"]) if row_s and row_s["value"] else ""
    except sqlite3.OperationalError:
        dismissed_raw = ""
    try:
        dismissed_keys = set(json.loads(dismissed_raw)) if dismissed_raw else set()
    except Exception:
        dismissed_keys = set()

    active_bills = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, account_id, match_merchant_regex, flow_type FROM bills WHERE is_active = 1"
        ).fetchall()
    ]

    tx_rows = conn.execute(
        """
        SELECT
            t.id, t.account_id, a.name AS account_name, t.tx_date, t.amount,
            t.merchant_raw, t.merchant_clean, t.category_id,
            c.name AS category_name, COALESCE(c.budget_bucket, 'flex') AS category_bucket
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.tx_date >= ?
          AND t.is_hidden = 0
          AND a.is_hidden = 0
          AND COALESCE(a.is_closed, 0) = 0
          AND COALESCE(t.is_split_parent, 0) = 0
          AND COALESCE(t.is_transfer, 0) = 0
          AND t.bill_id IS NULL
          AND COALESCE(t.is_bill, 0) = 0
          AND COALESCE(c.budget_bucket, 'flex') NOT IN ('transfer', 'ignored')
        ORDER BY t.tx_date ASC, t.id ASC
        """,
        (cutoff_iso,),
    ).fetchall()

    grouped: Dict[Tuple[int, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for r in tx_rows:
        d = dict(r)
        cat_name = (d.get("category_name") or "").strip().lower()
        if cat_name in ("interest", "credit card rewards", "interest & dividends"):
            continue
        fp = normalize_merchant_fingerprint(d.get("merchant_clean") or d.get("merchant_raw"))
        if not fp or fp in _GENERIC_NAMES:
            continue
        flow = "income" if float(d["amount"]) > 0 else "expense"
        grouped[(int(d["account_id"]), fp, flow)].append(d)

    suggestions: List[Dict[str, Any]] = []
    for (acct_id, fp, flow), items in grouped.items():
        if len(items) < 3:
            continue

        suggestion_key = f"{acct_id}:{fp}:{flow}"
        if suggestion_key in dismissed_keys:
            continue

        # Collapse multiple swipes on the same calendar date; skip high-frequency daily merchants (e.g. MTA/EWR coffee)
        by_date: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for it in items:
            by_date[it["tx_date"][:10]].append(it)
        distinct_dates = sorted(by_date.keys())
        if len(distinct_dates) < 3 or len(items) > len(distinct_dates) * 1.35:
            continue

        # Skip if an active bill already covers this account/merchant/flow
        sample_clean = (items[-1].get("merchant_clean") or items[-1].get("merchant_raw") or "").strip()
        sample_raw = (items[-1].get("merchant_raw") or "").strip()
        already_covered = False
        for b in active_bills:
            b_flow = (b.get("flow_type") or "expense").strip().lower()
            if b_flow != flow:
                continue
            if b.get("account_id") is not None and int(b["account_id"]) != acct_id:
                continue
            pat = (b.get("match_merchant_regex") or "").strip()
            if pat:
                try:
                    if re.search(pat, sample_clean, re.IGNORECASE) or re.search(pat, sample_raw, re.IGNORECASE):
                        already_covered = True
                        break
                except re.error:
                    pass
            b_fp = normalize_merchant_fingerprint(b.get("name"))
            if b_fp and (b_fp == fp or b_fp in fp or fp in b_fp):
                already_covered = True
                break
        if already_covered:
            continue

        parsed_dates = [date.fromisoformat(ds) for ds in distinct_dates]
        gaps = [(parsed_dates[i] - parsed_dates[i - 1]).days for i in range(1, len(parsed_dates))]
        if not gaps:
            continue
        med_gap = _median([float(g) for g in gaps])
        max_gap = max(gaps)

        # Staleness guard: skip cancelled subscriptions / ended recurring items
        days_since_last = (ref_day - parsed_dates[-1]).days
        max_stale_days = max(21, int(round(med_gap * 1.5 + 7))) if med_gap > 0 else 45
        if days_since_last > max_stale_days:
            continue

        amts = [round(abs(float(by_date[ds][-1]["amount"])), 2) for ds in distinct_dates]
        min_amt, max_amt = min(amts), max(amts)
        if min_amt <= 0:
            continue
        if (max_amt / min_amt) > 1.25 and (max_amt - min_amt) > 15.0:
            continue

        freq = None
        interval_count = 1
        monthly_days_out: List[int] = []
        doms = [dt.day for dt in parsed_dates]
        dom_std = _circular_day_std(doms)

        def _detect_semi_monthly_days(day_list: List[int]) -> Optional[List[int]]:
            # Detect two tight day-of-month clusters (e.g. 1st/15th, 1st/16th, 15th/30th)
            # so semi-monthly paychecks aren't misclassified as biweekly (14d).
            if len(day_list) < 4:
                return None
            low_half = [d for d in day_list if d <= 14]
            high_half = [d for d in day_list if d >= 15]
            if len(low_half) >= 2 and len(high_half) >= 2:
                c1 = int(round(_median([float(d) for d in low_half])))
                c2 = int(round(_median([float(d) for d in high_half])))
                if 11 <= (c2 - c1) <= 18:
                    if all(abs(d - c1) <= 3 for d in low_half) and all(abs(d - c2) <= 3 for d in high_half):
                        return sorted([c1, c2])
            # Also handle 15th & 1st/31st wrap-around (e.g. 14-16 and 28-31/1-2)
            mid_cluster = [d for d in day_list if 11 <= d <= 19]
            edge_cluster = [d for d in day_list if d <= 4 or d >= 27]
            if len(mid_cluster) >= 2 and len(edge_cluster) >= 2 and (len(mid_cluster) + len(edge_cluster) == len(day_list)):
                c_mid = int(round(_median([float(d) for d in mid_cluster])))
                if all(abs(d - c_mid) <= 3 for d in mid_cluster):
                    edge_mode = Counter(edge_cluster).most_common(1)[0][0]
                    return sorted([edge_mode, c_mid])
            return None

        if 6.0 <= med_gap <= 8.0 and len(distinct_dates) >= 5 and max_gap <= 10:
            freq, interval_count = "weekly", 1
        elif 12.0 <= med_gap <= 17.0 and len(distinct_dates) >= 4 and max_gap <= 20:
            semi_days = _detect_semi_monthly_days(doms)
            if semi_days:
                freq, interval_count, monthly_days_out = "monthly", 1, semi_days
            elif 13.0 <= med_gap <= 15.0 and max_gap <= 18:
                freq, interval_count = "weekly", 2
        elif 26.0 <= med_gap <= 35.0 and len(distinct_dates) >= 3 and max_gap <= 45 and dom_std <= 3.5:
            # Guard micro-purchases (< $5) strictly so casual coffee/snacks don't trigger unless clockwork
            if _median(amts) < 5.0 and (dom_std > 2.0 or (max_amt - min_amt) > 0.50):
                continue
            freq, interval_count = "monthly", 1
        elif 84.0 <= med_gap <= 96.0 and len(distinct_dates) >= 3 and dom_std <= 4.0:
            freq, interval_count = "monthly", 3

        if not freq:
            continue

        latest = by_date[distinct_dates[-1]][-1]
        cat_counts = Counter(int(it["category_id"]) for it in items if it.get("category_id") is not None)
        best_cat_id = cat_counts.most_common(1)[0][0] if cat_counts else None
        best_cat_name = next(
            (it.get("category_name") for it in reversed(items) if it.get("category_id") == best_cat_id),
            None,
        )

        # Pick mode/latest clean merchant name & build safe literal regex
        clean_names = Counter(
            clean_raw_merchant_string(it.get("merchant_clean") or it.get("merchant_raw") or "", amount=float(it["amount"]))
            for it in items
        )
        display_name = clean_names.most_common(1)[0][0]
        due_day = monthly_days_out[0] if monthly_days_out else Counter(doms).most_common(1)[0][0]

        first_raw_base = clean_raw_merchant_string(sample_raw, amount=float(latest["amount"]))
        match_token = first_raw_base if len(first_raw_base) >= 3 else display_name
        match_regex = re.escape(match_token)

        suggestions.append(
            {
                "suggestion_key": suggestion_key,
                "name": display_name,
                "account_id": acct_id,
                "account_name": latest.get("account_name"),
                "category_id": best_cat_id,
                "category_name": best_cat_name,
                "expected_amount": round(amts[-1], 2),
                "due_day": int(due_day),
                "monthly_days": monthly_days_out,
                "frequency": freq,
                "interval_count": interval_count,
                "anchor_date": distinct_dates[-1],
                "flow_type": flow,
                "is_subscription": 1 if (flow == "expense" and amts[-1] <= 60.0) else 0,
                "match_merchant_regex": match_regex,
                "occurrence_count": len(distinct_dates),
                "last_date": distinct_dates[-1],
            }
        )

    suggestions.sort(key=lambda s: (-int(s["occurrence_count"]), -float(s["expected_amount"]), s["name"]))
    return suggestions
