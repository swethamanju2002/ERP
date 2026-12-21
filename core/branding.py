"""The 'Errors2Experts' wordmark is always shown in the logo colours: Errors = red, 2 = amber, Experts = green."""
from django.utils.html import escape
from django.utils.safestring import mark_safe

NAME = "Errors2Experts"
WEBSITE_URL = "https://www.errors2experts.com/"
RED, AMBER, GREEN = "#D02828", "#F0C030", "#289830"
WORDMARK_HTML = (f'<span style="color:{RED}">Errors</span><span style="color:{AMBER}">2</span><span style="color:{GREEN}">Experts</span>')
WORDMARK_RL = f'<font color="{RED}">Errors</font><font color="{AMBER}">2</font><font color="{GREEN}">Experts</font>'


def brand_html(text):
    """Escape text for HTML and colour every 'Errors2Experts' in it."""
    return mark_safe(escape(text or "").replace(NAME, WORDMARK_HTML))  # noqa: S308 - text escaped first


def brand_rl(text):
    """Same for reportlab Paragraph markup."""
    return escape(text or "").replace(NAME, WORDMARK_RL)


INVOICE_TERMS = (
    "1. No Refund Policy: Fees once paid are non-refundable and non-transferable under any circumstances.\n"
    "2. Attendance Requirement: Students must maintain a minimum of 80% attendance to be eligible for the course completion certificate.\n"
    "3. Discipline: Students must respect and obey the instructions of trainers and staff and maintain proper discipline within the institute.\n"
    "4. Leave Policy: Students must inform the concerned trainer or management in advance regarding any leave or absence. Uninformed absences will be considered as unauthorized leave.\n"
    "5. Institute Rules: Students must follow all institute rules, complete assigned tasks, and maintain professional behaviour throughout the course."
)


def effective_terms(text):
    """Terms printed on invoices / receipts: the institute's standard terms, unless someone typed their own custom wording.
    Blank text and the old built-in placeholder ('agreed schedule ... computer-generated') both become the standard terms."""
    t = (text or "").strip()
    if not t or ("agreed schedule" in t and "computer-generated" in t):
        return INVOICE_TERMS
    return t