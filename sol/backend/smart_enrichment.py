import json
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple


# Prefixes banks & payment processors prepend to raw merchant strings
NOISE_PREFIX_RE = re.compile(
    r"^(?:TST\*\s*|SQ\s*\*\s*|SP\s+\*?\s*|PP\*\s*|PAYPAL\s*\*\s*|GOOGLE\s*\*\s*|APLPAY\s+|APPLE\.COM/BILL\s*|POS\s+DEBIT\s+|ACH\s+(?:DEBIT|CREDIT)\s+|CHECKCARD\s+\d*\s*|PURCHASE\s+AUTHORIZED\s+ON\s+\d{2}/\d{2}\s+)",
    re.IGNORECASE,
)

# Trailing store numbers, terminal IDs, state codes, and reference hashes
NOISE_SUFFIX_RE = re.compile(
    r"(?:\s+#\s*\d+|\s+\d{4,}|\s+x{2,}\d+|\s+STORE\s*\d+|\s+WHSE\s*#?\d+|\s+[A-Z]{2}\s*\d{5}(?:-\d{4})?)+$",
    re.IGNORECASE,
)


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
    (r"SHOPRITE|STOP\s*&\s*SHOP|ACME\s*MARKET", "Grocery Store", "Food", "Groceries", "GR", "#15803d"),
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
    # Entertainment & Streaming
    (r"NETFLIX", "Netflix", "Entertainment", "Streaming & Subscriptions", "N", "#dc2626"),
    (r"SPOTIFY", "Spotify", "Entertainment", "Streaming & Subscriptions", "S", "#16a34a"),
    (r"HULU", "Hulu", "Entertainment", "Streaming & Subscriptions", "HU", "#10b981"),
    (r"DISNEY\s*PLUS|DISNEY\+", "Disney+", "Entertainment", "Streaming & Subscriptions", "D+", "#0284c7"),
    (r"YOUTUBE\s*(?:TV|PREMIUM)", "YouTube", "Entertainment", "Streaming & Subscriptions", "YT", "#dc2626"),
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
    (r"UBER\b(?!\s*\*?\s*EATS)|LYFT\b|WAYMO", "Rideshare", "Auto & Transport", "Parking, Tolls & Transit", "RS", "#334155"),
    (r"FASTRAK|EZPASS|PARKMOBILE", "Parking & Tolls", "Auto & Transport", "Parking, Tolls & Transit", "PK", "#0ea5e9"),
    # Housing & Utilities
    (r"ROCKET\s*MTG|MORTGAGE", "Home Mortgage", "Housing", "Mortgage & Rent", "HM", "#0f766e"),
    (r"PACIFIC\s*GAS|PG&E|CITY\s*ELECTRIC|CON\s*ED|DUKE\s*ENERGY", "Electric & Gas Utility", "Housing", "Utilities (Electric, Water, Gas)", "⚡", "#d97706"),
    (r"AT&T\s*FIBER|ATT\*BILL|GOOGLE\s*FIBER|XFINITY|COMCAST|VERIZON\s*FIOS|T-?MOBILE", "Internet & Wireless", "Housing", "Internet & Phone", "🌐", "#0284c7"),
    (r"HOME\s*DEPOT", "The Home Depot", "Housing", "Home Maintenance & Supplies", "HD", "#ea580c"),
    (r"LOWE'?S", "Lowe's", "Housing", "Home Maintenance & Supplies", "LW", "#1d4ed8"),
    (r"ACE\s*HARDWARE", "Ace Hardware", "Housing", "Home Maintenance & Supplies", "AH", "#dc2626"),
    (r"IKEA\b", "IKEA", "Shopping & Household", "Electronics & Home Goods", "IK", "#0284c7"),
    # Shopping & Retail
    (r"AMZN|AMAZON(?:\.COM|\s*MKT)", "Amazon", "Shopping & Household", "Household Essentials", "AZ", "#d97706"),
    (r"TARGET\b", "Target", "Shopping & Household", "Household Essentials", "TG", "#dc2626"),
    (r"WAL-?MART|WM\s*SUPERCENTER", "Walmart", "Shopping & Household", "Household Essentials", "WM", "#0284c7"),
    (r"BEST\s*BUY", "Best Buy", "Shopping & Household", "Electronics & Home Goods", "BB", "#1d4ed8"),
    (r"APPLE\s*STORE", "Apple Store", "Shopping & Household", "Electronics & Home Goods", "AP", "#334155"),
    (r"REI\b|NORDSTROM|LULULEMON|NIKE\b", "Apparel & Gear", "Shopping & Household", "Clothing & Gear", "CL", "#0f766e"),
    (r"CHEWY|PETCO|PETSMART", "Pet Supplies", "Travel & Lifestyle", "Pets & Family", "🐾", "#ea580c"),
    # Health & Wellness
    (r"CVS|WALGREENS|RITE\s*AID", "Pharmacy", "Health & Wellness", "Medical, Dental & Pharmacy", "RX", "#dc2626"),
    (r"KAISER|ONE\s*MEDICAL|DENTAL|OPTOMETR", "Medical & Dental", "Health & Wellness", "Medical, Dental & Pharmacy", "MD", "#0d9488"),
    (r"EQUINOX|PELOTON|ORANGETHEORY|BOULDERING\s*GYM|CLIMBING\s*GYM|FITNESS", "Fitness & Gym", "Health & Wellness", "Fitness & Gym", "GY", "#0d9488"),
    # Travel
    (r"UNITED\s*AIR|DELTA\s*AIR|SOUTHWEST\s*AIR|AMERICAN\s*AIR|ALASKA\s*AIR", "Airline Flights", "Travel & Lifestyle", "Flights & Lodging", "✈️", "#0284c7"),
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
# Each entry maps a Plaid PFC code to (preferred_group_hints, preferred_name_hints)
# so it resolves cleanly against custom Monarch/Simplifi OR default Sol categories.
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
    # INCOME (v1 + v2)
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
    # FOOD_AND_DRINK
    "FOOD_AND_DRINK_RESTAURANT": _H_RESTAURANTS,
    "FOOD_AND_DRINK_FAST_FOOD": _H_RESTAURANTS,
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": _H_RESTAURANTS,
    "FOOD_AND_DRINK_COFFEE": _H_COFFEE,
    "FOOD_AND_DRINK_GROCERIES": _H_GROCERIES,
    "FOOD_AND_DRINK_VENDING_MACHINES": _H_RESTAURANTS,
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": _H_RESTAURANTS,
    # TRANSPORTATION
    "TRANSPORTATION_GAS": _H_GAS,
    "TRANSPORTATION_PARKING": _H_PARKING,
    "TRANSPORTATION_TOLLS": _H_PARKING,
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": _H_RIDESHARE,
    "TRANSPORTATION_PUBLIC_TRANSIT": _H_TRANSIT,
    "TRANSPORTATION_BIKES_AND_SCOOTERS": _H_TRANSIT,
    "TRANSPORTATION_OTHER_TRANSPORTATION": _H_PARKING,
    # TRAVEL
    "TRAVEL_FLIGHTS": _H_AIRFARE,
    "TRAVEL_LODGING": _H_HOTEL,
    "TRAVEL_RENTAL_CARS": _H_RENTAL_CAR,
    "TRAVEL_OTHER_TRAVEL": _H_ENTERTAINMENT,
    # ENTERTAINMENT
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": _H_ENTERTAINMENT,
    "ENTERTAINMENT_MUSIC_AND_AUDIO": _H_ENTERTAINMENT,
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": _H_ENTERTAINMENT,
    "ENTERTAINMENT_TV_AND_MOVIES": _H_ENTERTAINMENT,
    "ENTERTAINMENT_VIDEO_GAMES": _H_GAMING,
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": _H_ENTERTAINMENT,
    # GENERAL_MERCHANDISE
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
    # HOME_IMPROVEMENT
    "HOME_IMPROVEMENT_FURNITURE": _H_FURNITURE,
    "HOME_IMPROVEMENT_HARDWARE": _H_HOME_IMPROV,
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": _H_HOME_IMPROV,
    "HOME_IMPROVEMENT_SECURITY": _H_HOME_SERVICES,
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": _H_HOME_IMPROV,
    # MEDICAL
    "MEDICAL_DENTAL_CARE": _H_DENTIST,
    "MEDICAL_EYE_CARE": _H_EYECARE,
    "MEDICAL_NURSING_CARE": _H_MEDICAL,
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": _H_PHARMACY,
    "MEDICAL_PRIMARY_CARE": _H_MEDICAL,
    "MEDICAL_VETERINARY_SERVICES": _H_VET,
    "MEDICAL_OTHER_MEDICAL": _H_MEDICAL,
    # PERSONAL_CARE
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": _H_FITNESS,
    "PERSONAL_CARE_HAIR_AND_BEAUTY": _H_PERSONAL_CARE,
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": _H_PERSONAL_CARE,
    "PERSONAL_CARE_OTHER_PERSONAL_CARE": _H_PERSONAL_CARE,
    # GENERAL_SERVICES
    "GENERAL_SERVICES_ACCOUNTING_AND_FINANCIAL_PLANNING": _H_FIN_FEES,
    "GENERAL_SERVICES_AUTOMOTIVE": _H_AUTO_MAINT,
    "GENERAL_SERVICES_CHILDCARE": _H_PERSONAL_CARE,
    "GENERAL_SERVICES_CONSULTING_AND_LEGAL": _H_FIN_FEES,
    "GENERAL_SERVICES_EDUCATION": _H_SHOPPING,
    "GENERAL_SERVICES_INSURANCE": _H_HOME_INS,
    "GENERAL_SERVICES_POSTAGE_AND_SHIPPING": _H_SHOPPING,
    "GENERAL_SERVICES_STORAGE": _H_HOME_SERVICES,
    "GENERAL_SERVICES_OTHER_GENERAL_SERVICES": _H_HOME_SERVICES,
    # RENT_AND_UTILITIES
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": _H_ELECTRIC,
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": _H_INTERNET,
    "RENT_AND_UTILITIES_RENT": _H_RENT,
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": _H_WATER,
    "RENT_AND_UTILITIES_TELEPHONE": _H_PHONE,
    "RENT_AND_UTILITIES_WATER": _H_WATER,
    "RENT_AND_UTILITIES_OTHER_UTILITIES": _H_UTILITIES,
    # LOAN_PAYMENTS (v1 + v2)
    "LOAN_PAYMENTS_CAR_PAYMENT": _H_AUTO_PAY,
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": _H_CC_PAYMENT,
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": _H_MORTGAGE,
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": _H_FIN_FEES,
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": _H_FIN_FEES,
    "LOAN_PAYMENTS_OTHER_PAYMENT": _H_FIN_FEES,
    # BANK_FEES (v1 + v2)
    "BANK_FEES_ATM_FEES": _H_FIN_FEES,
    "BANK_FEES_FOREIGN_TRANSACTION_FEES": _H_FIN_FEES,
    "BANK_FEES_INSUFFICIENT_FUNDS": _H_FIN_FEES,
    "BANK_FEES_INTEREST_CHARGE": _H_FIN_FEES,
    "BANK_FEES_LATE_FEES": _H_FIN_FEES,
    "BANK_FEES_OVERDRAFT_FEES": _H_FIN_FEES,
    "BANK_FEES_OTHER_BANK_FEES": _H_FIN_FEES,
    # GOVERNMENT_AND_NON_PROFIT
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": _H_SHOPPING,
    "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES": _H_TAXES,
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": _H_TAXES,
    "GOVERNMENT_AND_NON_PROFIT_OTHER_GOVERNMENT_AND_NON_PROFIT": _H_TAXES,
    # TRANSFER_IN / TRANSFER_OUT (v1 + v2)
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


def clean_raw_merchant_string(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return "Unknown Merchant"

    # 1. Check known brand table first for canonical clean name
    for pattern, clean_name, _, _, _, _ in KNOWN_MERCHANTS:
        if re.search(pattern, text, re.IGNORECASE):
            return clean_name

    # 2. Strip POS noise prefixes and trailing store numbers/IDs
    cleaned = NOISE_PREFIX_RE.sub("", text).strip()
    cleaned = NOISE_SUFFIX_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    if not cleaned:
        cleaned = text

    # Convert screaming ALL-CAPS bank text into readable Title Case
    if cleaned.isupper() and len(cleaned) > 3:
        cleaned = cleaned.title()
        # Fix common possessives like Joe'S -> Joe's
        cleaned = re.sub(r"'S\b", "'s", cleaned)

    return cleaned


def resolve_merchant_brand(merchant_text: str) -> Dict[str, str]:
    text = (merchant_text or "").strip()
    for pattern, clean_name, _, _, badge, color in KNOWN_MERCHANTS:
        if re.search(pattern, text, re.IGNORECASE):
            return {"clean_name": clean_name, "badge": badge, "color": color}

    # Deterministic monogram + harmonious palette color for local merchants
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


def _find_best_category(
    cat_lookup: List[Dict[str, Any]],
    group_hints: Tuple[str, ...],
    name_hints: Tuple[str, ...],
) -> Optional[int]:
    """
    Resolves (group_hints, name_hints) against the user's actual Sol categories.
    Prefers exact name matches inside a matching group first (preventing collisions like
    'Auto & Transport > Gas' vs 'Bills & Utilities > Gas'), then exact name matches
    anywhere, then substring/token matches inside a matching group, then anywhere.
    """
    if not cat_lookup:
        return None

    def _grp_matches(cat: Dict[str, Any]) -> bool:
        if not group_hints:
            return False
        g = (cat.get("group_name") or "").lower()
        return any(gh in g for gh in group_hints)

    # Pass 1: Exact name match inside a matching group
    for nh in name_hints:
        nl = nh.lower()
        for c in cat_lookup:
            if c["name"].lower() == nl and _grp_matches(c):
                return int(c["id"])

    # Pass 2: Exact name match in any group
    for nh in name_hints:
        nl = nh.lower()
        for c in cat_lookup:
            if c["name"].lower() == nl:
                return int(c["id"])

    # Pass 3: Substring / token match inside a matching group
    for nh in name_hints:
        tok = nh.lower().split()[0]
        if len(tok) < 3:
            continue
        for c in cat_lookup:
            if tok in c["name"].lower() and _grp_matches(c):
                return int(c["id"])

    # Pass 4: Substring / token match in any group
    for nh in name_hints:
        tok = nh.lower().split()[0]
        if len(tok) < 3:
            continue
        for c in cat_lookup:
            if tok in c["name"].lower():
                return int(c["id"])

    # Pass 5: First category inside a matching group
    for gh in group_hints:
        for c in cat_lookup:
            if gh in (c.get("group_name") or "").lower():
                return int(c["id"])

    return None


def _guess_from_merchant_history(
    conn: sqlite3.Connection,
    merchant_raw: str,
    merchant_clean: str,
    amount: float,
    cat_lookup: List[Dict[str, Any]],
    exclude_tx_id: Optional[int] = None,
) -> Optional[int]:
    """
    Learns from the user's own categorized transaction history: if this exact merchant
    has been consistently categorized (>= 60% share) with the same sign direction,
    auto-assign that category.
    """
    norm_clean = (merchant_clean or "").strip().lower()
    norm_raw = (merchant_raw or "").strip().lower()
    if not norm_clean and not norm_raw:
        return None
    if norm_clean in ("unknown", "unknown merchant", "payment", "transfer", "deposit"):
        return None

    excl_id = int(exclude_tx_id) if exclude_tx_id is not None else -1
    sign_clause = "AND amount < 0" if amount < 0 else ("AND amount > 0" if amount > 0 else "")

    try:
        rows = conn.execute(
            f"""
            SELECT category_id, COUNT(*) AS cnt, MAX(tx_date) AS last_dt
            FROM transactions
            WHERE id != ?
              AND COALESCE(is_split_parent, 0) = 0
              AND is_hidden = 0
              AND category_id IS NOT NULL
              {sign_clause}
              AND (
                  (LOWER(TRIM(COALESCE(merchant_clean, ''))) = ? AND ? != '')
                  OR (LOWER(TRIM(COALESCE(merchant_raw, ''))) = ? AND ? != '')
              )
            GROUP BY category_id
            ORDER BY cnt DESC, last_dt DESC
            LIMIT 5
            """,
            (excl_id, norm_clean, norm_clean, norm_raw, norm_raw),
        ).fetchall()
    except sqlite3.OperationalError:
        return None

    if not rows:
        return None

    valid_ids = {int(c["id"]): c for c in cat_lookup}
    filtered = [(int(r["category_id"]), int(r["cnt"])) for r in rows if int(r["category_id"]) in valid_ids]
    if not filtered:
        return None

    total = sum(cnt for _, cnt in filtered)
    top_cat_id, top_cnt = filtered[0]
    if total > 0 and (top_cnt / total) >= 0.6:
        return top_cat_id
    return None


def _guess_from_plaid_pfc(
    raw_payload: Any,
    amount: float,
    cat_lookup: List[Dict[str, Any]],
) -> Optional[int]:
    """
    Maps Plaid's `personal_finance_category` (PFC v1 & v2: `detailed` first, then `primary`)
    from `raw_payload` onto the user's Sol categories.
    """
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

    # Never assign an outflow expense to Income via Plaid PFC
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
    exclude_tx_id: Optional[int] = None,
) -> Optional[int]:
    """
    Multi-tier auto-categorizer when NO user rule or recurring bill matched:
      1. Past Merchant History (learns from how you've categorized this merchant before)
      2. Plaid `personal_finance_category` (PFC v1 & v2 detailed -> primary mapping)
      3. Built-in KNOWN_MERCHANTS & KEYWORD_CATEGORY_FALLBACKS
      4. Large positive inflow fallback to Income
    """
    if cat_lookup is None:
        rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        cat_lookup = [dict(r) for r in rows]

    if not cat_lookup:
        return None

    # 1. Past merchant history (highest accuracy for repeat merchants & custom categories)
    hist_cat = _guess_from_merchant_history(
        conn,
        merchant_raw=merchant_raw,
        merchant_clean=merchant_clean,
        amount=amount,
        cat_lookup=cat_lookup,
        exclude_tx_id=exclude_tx_id,
    )
    if hist_cat is not None:
        return hist_cat

    # 2. Plaid personal_finance_category (PFC v1 & v2) for brand-new merchants
    pfc_cat = _guess_from_plaid_pfc(raw_payload, amount=amount, cat_lookup=cat_lookup)
    if pfc_cat is not None:
        return pfc_cat

    # 3. Built-in known brands & keyword heuristics (for CSV / manual entries)
    combined = f"{merchant_raw or ''} {merchant_clean or ''}".strip()
    if combined:
        for pattern, _, grp_hint, sub_hint, _, _ in KNOWN_MERCHANTS:
            if re.search(pattern, combined, re.IGNORECASE):
                if grp_hint == "Income" and amount < 0:
                    continue
                matched = _find_best_category(cat_lookup, (grp_hint.lower().split()[0],), (sub_hint,))
                if matched is not None:
                    return matched

        for pattern, grp_hint, sub_hint in KEYWORD_CATEGORY_FALLBACKS:
            if re.search(pattern, combined, re.IGNORECASE):
                matched = _find_best_category(cat_lookup, (grp_hint.lower().split()[0],), (sub_hint,))
                if matched is not None:
                    return matched

    # 4. Positive inflow fallback to Income if large deposit
    if amount >= 250:
        return _find_best_category(cat_lookup, ("income",), ("other income", "income"))

    return None
