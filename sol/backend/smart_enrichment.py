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
    # Restaurants & Delivery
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


def smart_guess_category_id(
    conn: sqlite3.Connection,
    merchant_raw: str,
    merchant_clean: str,
    amount: float,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
) -> Optional[int]:
    """
    Heuristic fallback auto-categorizer when NO user rule matched!
    Matches against KNOWN_MERCHANTS and KEYWORD_CATEGORY_FALLBACKS using existing DB categories.
    """
    if cat_lookup is None:
        rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        cat_lookup = [dict(r) for r in rows]

    combined = f"{merchant_raw or ''} {merchant_clean or ''}".strip()
    if not combined:
        return None

    def _find_cat(grp_hint: str, sub_hint: str) -> Optional[int]:
        sub_low = sub_hint.lower()
        grp_low = grp_hint.lower()
        # Exact subcategory match first
        for c in cat_lookup:
            if c["name"].lower() == sub_low:
                return int(c["id"])
        # Substring subcategory match
        for c in cat_lookup:
            if sub_low.split()[0] in c["name"].lower():
                return int(c["id"])
        # First subcategory in matching group
        for c in cat_lookup:
            if grp_low.split()[0] in c["group_name"].lower():
                return int(c["id"])
        return None

    for pattern, _, grp_hint, sub_hint, _, _ in KNOWN_MERCHANTS:
        if re.search(pattern, combined, re.IGNORECASE):
            # Avoid categorizing an expense as Paycheck unless amount > 0
            if grp_hint == "Income" and amount < 0:
                continue
            return _find_cat(grp_hint, sub_hint)

    for pattern, grp_hint, sub_hint in KEYWORD_CATEGORY_FALLBACKS:
        if re.search(pattern, combined, re.IGNORECASE):
            return _find_cat(grp_hint, sub_hint)

    # Positive inflow fallback to Income if large deposit
    if amount >= 250:
        return _find_cat("Income", "Other Income")

    return None
