"""Business constants carried over from the legacy Rails app (Pageant/Vote models)."""
from decimal import Decimal

CURRENCY_NAMES = {
    "USD": "US Dollar", "AUD": "Australian Dollar", "CAD": "Canadian Dollar", "EUR": "Euro",
    "GBP": "British Pound Sterling", "SGD": "Singapore Dollar", "PHP": "Philippine Peso",
    "ZAR": "South African Rand", "KES": "Kenyan Shilling", "UGX": "Ugandan Shilling",
    "TZS": "Tanzanian Shilling", "BRL": "Brazilian Real", "MYR": "Malaysian Ringgit",
    "THB": "Thai Baht", "VND": "Vietnamese Dong", "IDR": "Indonesian Rupiah",
    "BWP": "Botswana Pula", "NAD": "Namibian Dollar", "ZIG": "Zimbabwe Gold", "ZMW": "Zambian Kwacha",
}
CURRENCIES = list(CURRENCY_NAMES)

# Shown before the amounts in the rate table. Symbols ending in a letter get a space: "KSh 0.5", "$0.001".
CURRENCY_SYMBOLS = {
    "USD": "$", "AUD": "A$", "CAD": "C$", "EUR": "€", "GBP": "£", "SGD": "S$", "PHP": "₱", "ZAR": "R",
    "KES": "KSh", "UGX": "USh", "TZS": "TSh", "BRL": "R$", "MYR": "RM", "THB": "฿", "VND": "₫", "IDR": "Rp",
    "BWP": "P", "NAD": "N$", "ZIG": "ZiG", "ZMW": "K",
}


def currency_label(code: str) -> str:
    """Dropdown text, e.g. "USD – US Dollar ($)"."""
    return f"{code} – {CURRENCY_NAMES.get(code, code)} ({CURRENCY_SYMBOLS.get(code, code)})"

# key -> (label, IANA zone). Keys match the legacy DB values.
TIMEZONES = {
    "usa_nye_est": ("USA NYE (EST)", "America/New_York"),
    "usa_central_utc_minus_06": ("USA Central Time (UTC−6)", "America/Chicago"),
    "usa_mountain_mt": ("USA Mountain Time (MT)", "America/Denver"),
    "usa_pacific_pst": ("USA Pacific Time (PST)", "America/Los_Angeles"),
    "canada_est": ("Canada (EST)", "America/Toronto"),
    "united_kingdom_gmt_plus_1": ("United Kingdom (GMT+1)", "Europe/London"),
    "france_gmt_plus_2": ("France (GMT+2)", "Europe/Paris"),
    "spain_gmt_plus_2": ("Spain (GMT+2)", "Europe/Madrid"),
    "italy_gmt_plus_2": ("Italy (GMT+2)", "Europe/Rome"),
    "south_africa_gmt_plus_2": ("South Africa (GMT+2)", "Africa/Johannesburg"),
    "uganda_gmt_plus_3": ("Uganda (GMT+3)", "Africa/Nairobi"),
    "kenya_gmt_plus_3": ("Kenya (GMT+3)", "Africa/Nairobi"),
    "tanzania_gmt_plus_3": ("Tanzania (GMT+3)", "Africa/Nairobi"),
    "saudi_arabia_gmt_plus_3": ("Saudi Arabia (GMT+3)", "Asia/Riyadh"),
    "tanzania_gmt_plus_8": ("Philippines (GMT+8)", "Asia/Manila"),
    "australia_gmt_plus_10": ("Australia (GMT+10)", "Australia/Sydney"),
}
TIMEZONE_DEFAULT = "tanzania_gmt_plus_8"  # Asia/Manila: every PH pageant runs on Philippine time

# PageantVote PH is single-currency: every pageant votes and pays in pesos (legacy Pageant::VOTING_CURRENCY).
SITE_CURRENCY = "PHP"

# Payment methods, in default display order (user's order, 2026-12-04). exclude = pageant currencies the method can't take.
PAYMENT_METHODS = {
    # GCash only: the gateway limits PH's PayMongo checkout to it (SITE_PAGEANTVOTEPH_PAYMONGO_METHODS=gcash).
    "paymongo": {"name": "PayMongo", "info": "GCash",
                 "exclude": ["SGD", "ZAR", "KES", "UGX", "TZS", "BRL", "MYR", "THB", "VND", "IDR", "BWP", "NAD", "ZIG", "ZMW"]},
    "paypal": {"name": "PayPal", "info": "Visa | MasterCard | American Express | Discover Network", "exclude": []},
    "stripe": {"name": "Stripe", "info": "Visa | MasterCard | American Express | Discover Network", "exclude": []},
    "tazapay": {"name": "Tazapay", "info": "Mobile Money | Bank Transfer | Local Payment", "exclude": []},
    "deposit": {"name": "Direct Deposit", "info": "Bank Deposit | Local Payment", "exclude": []},
}
GATEWAY_METHODS = ("tazapay", "paypal", "stripe", "paymongo")

# Fees added on top of the package price, per method (legacy Pageant/Vote constants)
PROCESSING_FEE = {
    "paypal": Decimal("0.05"),
    "stripe": Decimal("0.05"),
    "paymongo": Decimal("0.03"),
    "tazapay": Decimal("0"),
    "deposit": Decimal("0"),
}
STRIPE_SERVICE_FEE = Decimal("0.30")  # flat, USD

# Provider fees the voter pays on top, so that after the provider's cut we receive the package price
# (user's rule, 2026-12-04): total = (price + fixed) / (1 - percent), rounded up to the cent.
# (percent, fixed fee, currency of the fixed fee). These replace PROCESSING_FEE and the stored
# per-package totals (packages.<method>_price) for these methods.
GROSS_UP_FEES = {
    "paymongo": (Decimal("0.025"), Decimal("0"), "PHP"),    # GCash 2.5%
    "paypal": (Decimal("0.044"), Decimal("15"), "PHP"),     # PayPal PH cross-border 4.4% + fixed fee
    "stripe": (Decimal("0.039"), Decimal("2.35"), "HKD"),   # Stripe HK, non-HK cards 3.9% + HK$2.35
}
# PayPal's fixed fee in the currency charged (a currency not listed: the ₱15 converted).
PAYPAL_FIXED_FEE = {"PHP": Decimal("15"), "USD": Decimal("0.30"), "AUD": Decimal("0.30"), "CAD": Decimal("0.30"),
                    "EUR": Decimal("0.35"), "GBP": Decimal("0.20"), "HKD": Decimal("2.35"), "SGD": Decimal("0.50"),
                    "JPY": Decimal("40"), "NZD": Decimal("0.45")}

# PayMongo only takes PHP: these currencies are converted at a fixed rate (then the GCash fee is added).
PAYMONGO_CONVERSION = {"USD": Decimal("63"), "AUD": Decimal("47"), "CAD": Decimal("47"),
                       "EUR": Decimal("74"), "GBP": Decimal("93")}

BOOST_CODE = "PV-"
PREMIUM_CODE = "PR-"
BOOST_COMMISSION = Decimal("0.7")   # organizer's share of a boost purchase
PREMIUM_DAYS = 30
PROMO_MULTIPLIERS = ("x2", "x3")
PHOTO_LIMIT = 5
WITHDRAWAL_MINIMUM = Decimal("100")  # pesos (legacy PH: "Php 100.00 or greater")
CURRENCY_SYMBOL = "₱"
IP_REVOTE_SECONDS = 5 * 3600        # same IP within 5h must pass reCAPTCHA
BOOST_CUTOFF_SECONDS = 180          # boosts close 3 minutes before voting ends

CATEGORIES = {
    "male_and_female": "Male & Female",
    "male_only": "Male Only",
    "female_only": "Female Only",
    "other": "Other",
}

# Content areas that are building blocks, not standalone pages
CONTENT_NO_PREVIEW = {"home-section", "sidebar-section", "side-images", "side-script", "home-lower-section"}

# Infographic templates (pageant organizer tool)
INFOGRAPH_CATEGORIES = {
    "winner": "Overall Winner",
    "winner_new": "Congratulations Winner",
    "m_winner": "Male Winner",
    "f_winner": "Female Winner",
    "winner_new_m": "Congratulations Male Winner",
    "winner_new_f": "Congratulations Female Winner",
    "top_contestants": "Top 10 Contestants",
    "top10_a": "Top 10 - A",
    "top10_b": "Top 10 - B",
    "top5_a": "Top 5 - A",
    "top5_b": "Top 5 - B",
    "top_m_contestants": "Top 10 Male Contestants",
    "top_f_contestants": "Top 10 Female Contestants",
    "top_cat_new": "Top 9 Contestants",
    "top_cat_new_m": "Top 9 Male Contestants",
    "top_cat_new_f": "Top 9 Female Contestants",
    "top_all_new": "Top 5 Male & Female Contestants",
}
# Modern designs (2026-12-10): category -> (how many, style). A = dark "race for the crown", B = light podium.
INFOGRAPH_MODERN = {"top10_a": (10, "a"), "top10_b": (10, "b"), "top5_a": (5, "a"), "top5_b": (5, "b")}
