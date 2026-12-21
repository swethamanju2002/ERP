"""Lead logic: sheet import (column auto-mapping, duplicate detection), assignment chain, timeline, follow-up discipline, statistics."""
import csv
import io
import re
import uuid
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from admissions.models import Course
from core import roles as R
from core.audit import log_audit
from core.emailing import queue_email, site_url
from core.models import EmailLog, private_storage
from core.notifications import notify
from core.utils import today
from .models import Lead, LeadActivity, LeadBatch, phone_key

MAX_ROWS = 5000
MAX_FILE_MB = 8


class LeadError(Exception):
    pass


# ====================================================================== sheet import
def _norm(h):
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


FIELD_SYNONYMS = {
    "name": ["name", "fullname", "contactname", "studentname", "candidatename", "leadname", "contactperson", "customername", "clientname", "person"],
    "phone": ["phone", "mobile", "mobilenumber", "phonenumber", "contactnumber", "contactno", "whatsapp", "whatsappnumber", "cell", "mobileno", "phoneno", "number"],
    "email": ["email", "emailid", "emailaddress", "mail"],
    "city": ["city", "location", "place", "town", "area"],
    "notes": ["notes", "remarks", "comments", "note", "remark"],
    # training
    "course": ["course", "courseinterested", "interestedcourse", "program", "programme", "technology", "training", "coursename"],
    "qualification": ["qualification", "education", "degree", "educationalqualification"],
    "college": ["college", "collegename", "institute", "university", "school", "organization"],
    "year_of_study": ["year", "yearofstudy", "experience", "passingyear", "passoutyear", "yearofpassing"],
    "preferred_mode": ["mode", "preferredmode", "classmode", "learningmode"],
    "preferred_batch": ["batch", "timing", "preferredbatch", "batchtiming", "preferredtiming"],
    # services
    "company": ["company", "companyname", "organisation", "business", "firm", "businessname", "organizationname"],
    "designation": ["designation", "title", "role", "position", "jobtitle"],
    "service_type": ["service", "servicetype", "requirementtype", "interestedservice", "lookingfor", "servicerequired"],
    "budget": ["budget", "estimatedbudget", "projectbudget"],
    "expected_timeline": ["timeline", "expectedtimeline", "deadline", "duration", "expectedtime"],
    "requirement": ["requirement", "requirements", "projectdetails", "description", "details", "projectdescription"],
}
LINE_FIELDS = {
    Lead.TRAINING: ["name", "phone", "email", "city", "course", "qualification", "college", "year_of_study", "preferred_mode", "preferred_batch", "notes"],
    Lead.SERVICES: ["name", "phone", "email", "city", "company", "designation", "service_type", "budget", "expected_timeline", "requirement", "notes"],
}
FIELD_LABELS = {"name": "Contact name", "phone": "Phone", "email": "Email", "city": "City", "notes": "Notes", "course": "Course", "qualification": "Qualification", "college": "College / company",
                "year_of_study": "Year / experience", "preferred_mode": "Mode", "preferred_batch": "Preferred timing", "company": "Company", "designation": "Designation",
                "service_type": "Service needed", "budget": "Budget", "expected_timeline": "Timeline", "requirement": "Requirement"}
SERVICE_WORDS = [("WEB", ("web", "website", "portal", "wordpress", "ecommerce")), ("MOBILE", ("mobile", "android", "ios", "app")), ("SOFTWARE", ("erp", "crm", "software", "custom")),
                 ("TESTING", ("test", "qa", "quality")), ("CLOUD", ("cloud", "devops", "aws", "azure", "hosting")), ("DIGITAL", ("marketing", "seo", "social", "digital", "ads")),
                 ("SUPPORT", ("support", "amc", "maintenance", "network")), ("CORPORATE_TRAINING", ("training", "workshop", "corporate"))]


def _read_upload(f):
    """-> (headers, rows) from an .xlsx or .csv upload. Content is checked, not just the extension."""
    name = (getattr(f, "name", "") or "").lower()
    raw = f.read()
    f.seek(0)
    if len(raw) > MAX_FILE_MB * 1024 * 1024:
        raise LeadError(f"The file is larger than {MAX_FILE_MB} MB. Split it into smaller sheets.")
    rows = []
    if name.endswith((".xlsx", ".xlsm")):
        if not raw.startswith(b"PK"):
            raise LeadError("This is not a valid Excel (.xlsx) file.")
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb.worksheets[0]
            for row in ws.iter_rows(values_only=True):
                rows.append(["" if c is None else str(c).strip() for c in row])
                if len(rows) > MAX_ROWS + 1:
                    break
        except Exception:
            raise LeadError("The Excel file could not be read (is it password protected or corrupted?).")
    elif name.endswith(".csv"):
        text = None
        for enc in ("utf-8-sig", "utf-16", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        if text is None:
            raise LeadError("The CSV file encoding is not supported. Save it as UTF-8 CSV.")
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))][: MAX_ROWS + 1]
    else:
        raise LeadError("Upload an Excel (.xlsx) or CSV file. For .xls or Google Sheets, use File > Download > .xlsx.")
    rows = [r for r in rows if any(c for c in r)]
    if len(rows) < 2:
        raise LeadError("The sheet needs a header row and at least one data row.")
    if len(rows) - 1 > MAX_ROWS:
        raise LeadError(f"More than {MAX_ROWS} rows. Please split the sheet.")
    return [str(h) for h in rows[0]], rows[1:]


def map_columns(headers, line):
    """{field: column index} by matching header names; also returns headers nobody matched."""
    wanted = LINE_FIELDS[line]
    mapping = {}
    for idx, h in enumerate(headers):
        key = _norm(h)
        for field in wanted:
            if field not in mapping and key in FIELD_SYNONYMS[field]:
                mapping[field] = idx
                break
    unmapped = [h for i, h in enumerate(headers) if i not in mapping.values() and h]
    return mapping, unmapped


def _clean_phone(v):
    """Sheets often hand numbers over as floats (9876543210.0) or in scientific notation (9.87654321E+9); strip that BEFORE removing non-digits,
    otherwise the '.0' turns into an extra trailing zero and the first digit gets cut off."""
    if isinstance(v, float) and v == v and v.is_integer():
        v = int(v)
    text = str(v if v is not None else "").strip()
    if re.fullmatch(r"\d+(\.\d+)?[eE]\+?\d+", text):
        try:
            text = format(Decimal(text), "f")
        except InvalidOperation:
            pass
    text = re.sub(r"\.0*$", "", text)  # "9876543210.0" -> "9876543210"
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 12 and digits.startswith("91"):
        digits = digits[-10:]
    return digits[-10:] if len(digits) >= 10 else digits


def _parse_budget(v):
    s = str(v or "").lower().replace(",", "").replace("₹", "").replace("rs.", "").replace("rs", "").strip()
    if not s:
        return None
    mult = Decimal(1)
    if s.endswith("lakhs") or s.endswith("lakh") or s.endswith("l"):
        mult, s = Decimal(100000), re.sub(r"[a-z]+$", "", s)
    elif s.endswith("k"):
        mult, s = Decimal(1000), s[:-1]
    try:
        return (Decimal(s.strip()) * mult).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _service_type(v):
    s = str(v or "").lower()
    for code, words in SERVICE_WORDS:
        if any(w in s for w in words):
            return code
    return "OTHER" if s else ""


def parse_sheet(f, line):
    """Parse + validate every row. Returns a dict used by the preview page and the final import."""
    headers, rows = _read_upload(f)
    mapping, unmapped = map_columns(headers, line)
    if "name" not in mapping or "phone" not in mapping:
        raise LeadError("Could not find a Name column and a Phone column. Download the template and use its headers. Columns found: " + ", ".join(h for h in headers if h))
    courses = {c.name.lower(): c for c in Course.objects.filter(is_active=True)}
    existing = set(Lead.objects.filter(line=line).exclude(phone_key="").values_list("phone_key", flat=True))
    seen, out = set(), []
    counts = {"valid": 0, "duplicate": 0, "invalid": 0}
    for n, r in enumerate(rows, start=2):
        get = lambda fld: (r[mapping[fld]] if fld in mapping and mapping[fld] < len(r) else "").strip()  # noqa: E731
        data = {fld: get(fld) for fld in mapping}
        data["phone"] = _clean_phone(data.get("phone"))
        problems = []
        if not data.get("name"):
            problems.append("name missing")
        if len(data["phone"]) < 10:
            problems.append("phone must have 10 digits")
        if data.get("email"):
            try:
                validate_email(data["email"])
            except ValidationError:
                problems.append("invalid email")
        status, note = "valid", ""
        if problems:
            status, note = "invalid", ", ".join(problems)
        elif data["phone"] in existing:
            status, note = "duplicate", "already in the system"
        elif data["phone"] in seen:
            status, note = "duplicate", "repeated in this sheet"
        if status == "valid":
            seen.add(data["phone"])
            if line == Lead.TRAINING:
                cname = data.pop("course", "")
                c = courses.get(cname.lower()) if cname else None
                if cname and not c:
                    c = next((v for k, v in courses.items() if cname.lower() in k or k in cname.lower()), None)
                data["course_obj"] = c.pk if c else None
                if cname and not c:
                    data["notes"] = (f"Course interest (sheet): {cname}. " + data.get("notes", "")).strip()
                mode = data.get("preferred_mode", "").upper()
                data["preferred_mode"] = "ONLINE" if "ON" in mode else "OFFLINE" if mode.startswith(("OFF", "CLASS")) else "HYBRID" if "HYB" in mode else ""
            else:
                raw_service = data.get("service_type", "")
                data["service_type"] = _service_type(raw_service)
                if raw_service and data["service_type"] == "OTHER":
                    data["requirement"] = (f"Service (sheet): {raw_service}. " + data.get("requirement", "")).strip()
                data["budget"] = str(_parse_budget(data.get("budget"))) if _parse_budget(data.get("budget")) is not None else ""
        counts[status] += 1
        out.append({"row": n, "status": status, "note": note, "data": data})
    return {"headers": headers, "mapping": mapping, "unmapped": unmapped, "rows": out, "counts": counts, "total": len(rows)}


def stash_upload(f):
    """Keep the uploaded sheet in private storage between preview and confirm (no big data in the session)."""
    ext = ".xlsx" if f.name.lower().endswith((".xlsx", ".xlsm")) else ".csv"
    path = private_storage.save(f"lead_uploads/{uuid.uuid4().hex}{ext}", f)
    return path


def open_stash(path):
    return private_storage.open(path, "rb")


def stashed_upload(path, original_name):
    """Re-open the stashed sheet as an UploadedFile-like object for parse_sheet()."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    with private_storage.open(path, "rb") as fh:
        return SimpleUploadedFile(original_name, fh.read())


def drop_stash(path):
    try:
        private_storage.delete(path)
    except Exception:  # pragma: no cover - best effort cleanup
        pass


@transaction.atomic
def import_sheet(actor, parsed, *, line, name, file_name, source, team_lead=None, owner=None, source_code="EXCEL", campaign=None):
    """Create the batch and the leads for every valid row. Duplicates and invalid rows are skipped and counted."""
    batch = LeadBatch.objects.create(name=name[:120], line=line, source=source[:60], file_name=file_name[:200], uploaded_by=actor, total_rows=parsed["total"],
                                     duplicates=parsed["counts"]["duplicate"], invalid=parsed["counts"]["invalid"], team_lead=team_lead or (owner.reports_to if owner and owner.role == R.BDE_HEAD else None))
    now = timezone.now()
    leads = []
    for r in parsed["rows"]:
        if r["status"] != "valid":
            continue
        d = r["data"]
        kw = dict(line=line, name=d["name"][:120], phone=d["phone"], phone_key=phone_key(d["phone"]), email=d.get("email", ""), city=d.get("city", "")[:80], notes=d.get("notes", ""),
                  source=source_code, campaign=campaign, batch=batch, created_by=actor, created_at=now)
        if line == Lead.TRAINING:
            kw.update(course_id=d.get("course_obj"), qualification=d.get("qualification", "")[:80], college=d.get("college", "")[:120], year_of_study=d.get("year_of_study", "")[:40],
                      preferred_mode=d.get("preferred_mode", ""), preferred_batch=d.get("preferred_batch", "")[:60])
        else:
            kw.update(company=d.get("company", "")[:140], designation=d.get("designation", "")[:80], service_type=d.get("service_type", ""), expected_timeline=d.get("expected_timeline", "")[:60],
                      requirement=d.get("requirement", ""), budget=Decimal(d["budget"]) if d.get("budget") else None)
        if team_lead:
            kw.update(team_lead=team_lead, assigned_by=actor, assigned_at=now)
        if owner:
            kw.update(owner=owner, team_lead=team_lead or (owner.reports_to if owner.reports_to and owner.reports_to.role == R.BDE_HEAD else None), assigned_by=actor, assigned_at=now)
        leads.append(Lead(**kw))
    Lead.objects.bulk_create(leads, batch_size=500, ignore_conflicts=True)
    created = list(Lead.objects.filter(batch=batch))
    batch.imported = len(created)
    batch.save(update_fields=["imported"])
    target = owner or team_lead
    acts = [LeadActivity(lead=l, user=actor, kind=LeadActivity.SYSTEM, summary=f"Imported from sheet '{batch.name}'" + (f" and assigned to {target}" if target else " (unassigned pool)")) for l in created]
    LeadActivity.objects.bulk_create(acts, batch_size=500)
    log_audit("LEAD_SHEET_IMPORTED", actor=actor, obj=batch, new={"imported": batch.imported, "duplicates": batch.duplicates, "invalid": batch.invalid, "line": line})
    if target and created:
        _mail_assignment(target, actor, len(created), f"sheet '{batch.name}'")
    return batch


def template_workbook(line):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Leads"
    cols = [FIELD_LABELS[f] for f in LINE_FIELDS[line]]
    ws.append(cols)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="C8102E")
    sample = {Lead.TRAINING: ["Asha K", "9876543210", "asha@example.com", "Chennai", "Python Full Stack", "B.E CSE", "ABC College", "Final year", "Classroom", "Weekday evening", "Called from college list"],
              Lead.SERVICES: ["Ravi Kumar", "9876543211", "ravi@acme.example", "Bengaluru", "Acme Retail Pvt Ltd", "Operations Head", "Website / web app", "150000", "2 months", "Needs an online ordering website", ""]}[line]
    ws.append(sample)
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = max(16, len(c) + 4)
    return wb


# ====================================================================== assignment chain
def visible_leads(user):
    qs = Lead.objects.select_related("owner", "team_lead", "course", "batch")
    if user.role in R.LEAD_MANAGERS:
        return qs
    if user.role == R.BDE_HEAD:
        return qs.filter(Q(team_lead=user) | Q(owner=user) | Q(owner__reports_to=user))
    if user.role == R.MARKETING_LEAD:  # the marketing head follows every campaign-sourced lead
        return qs.filter(Q(campaign__isnull=False) | Q(created_by=user) | Q(owner=user))
    if user.role in (R.DME, R.MKT_INTERN):  # marketing staff see only the leads they logged themselves
        return qs.filter(Q(created_by=user) | Q(owner=user))
    return qs.filter(owner=user)


def assignable_targets(actor):
    """Who this person may hand leads to. Founder/Manager: BDE Leads, any executive/intern/employee, and Founder / Manager (themselves included). BDE Lead: only their own team."""
    base = User.objects.filter(is_active=True, role__in=(R.BDE_HEAD, R.BDE, R.INTERN, R.EMPLOYEE)).exclude(pk=actor.pk)
    if actor.role in R.LEAD_MANAGERS:
        top = User.objects.filter(is_active=True, role__in=(R.FOUNDER, R.MANAGER))  # includes the person themselves: a Founder / Manager may keep leads personally
        return (base | top).distinct().order_by("role", "first_name", "username")
    if actor.role == R.BDE_HEAD:
        return base.filter(reports_to=actor).order_by("first_name", "username")
    return User.objects.none()


def _mail_assignment(target, actor, n, what):
    if target.pk == actor.pk:  # assigning to yourself needs no "assigned to you" notification / email
        return
    notify(target, f"{n} lead(s) assigned to you", f"{actor} assigned {n} lead(s) from {what}.", url="/leads/", kind="LEAD")
    if target.email:
        queue_email(to=target.email, subject=f"{n} lead(s) assigned to you", heading="New leads assigned", lines=[f"{actor} assigned {n} lead(s) from {what} to you."],
                    action_url=site_url("/leads/"), action_label="Open my leads", email_type="LEAD_ASSIGNED", related_type="Lead", related_label=what[:100])


@transaction.atomic
def assign(actor, lead_ids, target):
    """Move leads one step down the chain. Returns the number of leads moved."""
    if not assignable_targets(actor).filter(pk=target.pk).exists():
        raise LeadError("You cannot assign leads to this person.")
    leads = list(visible_leads(actor).filter(pk__in=lead_ids, status__in=Lead.OPEN).select_for_update(of=("self",)))
    if not leads:
        raise LeadError("No open leads selected.")
    now = timezone.now()
    for l in leads:
        if target.role == R.BDE_HEAD:
            l.team_lead, l.owner = target, None  # back into that lead's pool for further distribution
        else:
            l.owner = target
            if actor.role == R.BDE_HEAD:
                l.team_lead = actor
            elif target.reports_to and target.reports_to.role == R.BDE_HEAD:
                l.team_lead = target.reports_to
        l.assigned_by, l.assigned_at = actor, now
        l.save(update_fields=["team_lead", "owner", "assigned_by", "assigned_at", "updated_at"])
    LeadActivity.objects.bulk_create([LeadActivity(lead=l, user=actor, kind=LeadActivity.ASSIGN, summary=f"Assigned to {target}") for l in leads])
    log_audit("LEADS_ASSIGNED", actor=actor, new={"to": target.username, "count": len(leads)})
    transaction.on_commit(lambda: _mail_assignment(target, actor, len(leads), "the lead pool"))
    return len(leads)


@transaction.atomic
def distribute_evenly(actor, lead_ids):
    """Round-robin the selected open leads over the team (BDE Lead) or over all BDE Leads (Founder/Manager); least-loaded person first."""
    if actor.role == R.BDE_HEAD:
        pool = list(assignable_targets(actor))
    elif actor.role in R.LEAD_MANAGERS:
        pool = list(User.objects.filter(is_active=True, role=R.BDE_HEAD))
    else:
        raise LeadError("You cannot distribute leads.")
    if not pool:
        raise LeadError("There is nobody to distribute to. Set 'Reports to' on your team members first.")
    leads = list(visible_leads(actor).filter(pk__in=lead_ids, status__in=Lead.OPEN))
    if not leads:
        raise LeadError("No open leads selected.")
    load = {u.pk: Lead.objects.filter(Q(owner=u) | Q(team_lead=u, owner__isnull=True), status__in=Lead.OPEN).count() for u in pool}
    per_target = defaultdict(list)
    for l in leads:
        t = min(pool, key=lambda u: load[u.pk])
        per_target[t.pk].append(l.pk)
        load[t.pk] += 1
    users = {u.pk: u for u in pool}
    for pk, ids in per_target.items():
        assign(actor, ids, users[pk])
    return {str(users[pk]): len(ids) for pk, ids in per_target.items()}


# ====================================================================== timeline / pipeline
def can_work(user, lead):
    return visible_leads(user).filter(pk=lead.pk).exists()


@transaction.atomic
def log_conversation(lead, user, *, kind, direction="OUT", outcome="", summary="", duration_min=None, next_follow_up=None, new_status=""):
    if kind not in LeadActivity.CONVERSATIONS and kind != LeadActivity.NOTE:
        raise LeadError("Unknown conversation type.")
    now = timezone.now()
    act = LeadActivity.objects.create(lead=lead, user=user, kind=kind, direction=direction if kind != LeadActivity.NOTE else "", outcome=outcome, summary=summary.strip(),
                                      duration_min=duration_min, next_follow_up=next_follow_up, created_at=now)
    if kind in LeadActivity.CONVERSATIONS:
        lead.last_contacted_at = now
        if lead.status == Lead.NEW:
            lead.status = Lead.CONTACTED
            act.status_after = Lead.CONTACTED
            act.save(update_fields=["status_after"])
    if next_follow_up:
        lead.next_follow_up = next_follow_up
    lead.save()
    if new_status and new_status != lead.status:
        change_status(lead, user, new_status)
    return act


@transaction.atomic
def change_status(lead, user, status, *, deal_value=None, lost_reason=""):
    if status not in dict(Lead.STATUSES):
        raise LeadError("Unknown status.")
    if status == Lead.LOST and not lost_reason.strip():
        raise LeadError("Give the reason this lead was lost.")
    old = lead.status
    lead.status = status
    if status == Lead.WON:
        lead.won_at, lead.next_follow_up = timezone.now(), None
        if deal_value is not None:
            lead.deal_value = deal_value
    elif status == Lead.LOST:
        lead.lost_reason, lead.next_follow_up = lost_reason.strip()[:160], None
    else:
        lead.won_at = None
    lead.save()
    labels = Lead.STAGE_LABELS[lead.line]
    LeadActivity.objects.create(lead=lead, user=user, kind=LeadActivity.STATUS, status_after=status,
                                summary=f"{labels[old]} → {labels[status]}" + (f" · reason: {lost_reason}" if status == Lead.LOST else "") + (f" · value Rs. {deal_value}" if status == Lead.WON and deal_value else ""))
    log_audit("LEAD_STATUS", actor=user, obj=lead, previous={"status": old}, new={"status": status})
    return lead


# ====================================================================== statistics
def funnel(qs, line):
    counts = dict(qs.filter(line=line).values_list("status").annotate(n=Count("id")))
    return [{"code": code, "label": Lead.STAGE_LABELS[line][code], "count": counts.get(code, 0)} for code, _ in Lead.STATUSES]


def team_table(user):
    """Per-person workload & results for the people whose leads this user can see."""
    qs = visible_leads(user)
    t = today()
    rows = (qs.exclude(owner__isnull=True).values("owner").annotate(
        total=Count("id"), open=Count("id", filter=Q(status__in=Lead.OPEN)), won=Count("id", filter=Q(status=Lead.WON)), lost=Count("id", filter=Q(status=Lead.LOST)),
        due=Count("id", filter=Q(status__in=Lead.OPEN, next_follow_up=t)), overdue=Count("id", filter=Q(status__in=Lead.OPEN, next_follow_up__lt=t)),
        untouched=Count("id", filter=Q(status=Lead.NEW))))
    names = {u.pk: u for u in User.objects.filter(pk__in=[r["owner"] for r in rows])}
    out = []
    for r in rows:
        closed = r["won"] + r["lost"]
        out.append({**r, "user": names.get(r["owner"]), "conversion": round(r["won"] * 100 / closed, 1) if closed else None})
    return sorted(out, key=lambda x: (-x["overdue"], -x["open"]))


# ====================================================================== daily digest
def send_followup_digests(on=None):
    """Daily reminders for the BDE side, by email AND in the notification centre.

    Each owner is told about (a) follow-ups due today, (b) overdue follow-ups and (c) open leads that were contacted but have NO next follow-up date
    (the date was forgotten). BDE Leads also get a per-person summary. Re-running on the same day is harmless. Returns the number of emails queued.
    """
    on = on or today()
    sent = 0
    open_owned = Lead.objects.filter(status__in=Lead.OPEN, owner__isnull=False, owner__is_active=True).select_related("owner", "owner__reports_to")
    by_owner, missing_by_owner = defaultdict(list), defaultdict(list)
    for l in open_owned.filter(next_follow_up__lte=on).order_by("next_follow_up"):
        by_owner[l.owner].append(l)
    for l in open_owned.filter(next_follow_up__isnull=True).exclude(status=Lead.NEW).order_by("updated_at"):
        missing_by_owner[l.owner].append(l)
    already = set(EmailLog.objects.filter(email_type="LEAD_DIGEST", created_at__date=on).values_list("recipient", flat=True))
    for owner in set(by_owner) | set(missing_by_owner):
        items, missing = by_owner.get(owner, []), missing_by_owner.get(owner, [])
        overdue = [l for l in items if l.next_follow_up < on]
        bits = []
        if items:
            bits.append(f"{len(items)} follow-up(s) due ({len(overdue)} overdue)")
        if missing:
            bits.append(f"{len(missing)} lead(s) with no follow-up date")
        title = "Lead follow-up reminder: " + ", ".join(bits)
        notify(owner, title, "Open your follow-ups, contact the leads and set the next follow-up date on each.", url="/leads/followups/" if items else "/leads/list/?followup=none", kind="LEAD", once_per_day=True)
        if not owner.email or owner.email in already:
            continue
        rows = [(f"{l.name} ({l.get_line_display()})", f"{l.next_follow_up:%d %b}" + (" - OVERDUE" if l.next_follow_up < on else "")) for l in items[:10]]
        rows += [(f"{l.name} ({l.get_line_display()})", "no follow-up date set") for l in missing[:10]]
        lines = [f"You have {', '.join(bits)}."]
        if missing:
            lines.append("Every open lead needs its next follow-up date - please set one on each lead listed below.")
        queue_email(to=owner.email, subject=title, heading="Your lead follow-ups", lines=lines, rows=rows, action_url=site_url("/leads/followups/"), action_label="Open follow-ups",
                    email_type="LEAD_DIGEST")
        sent += 1
    # team summary for BDE Leads
    for lead_user in User.objects.filter(role=R.BDE_HEAD, is_active=True):
        per = defaultdict(lambda: [0, 0])
        for o, ls in by_owner.items():
            if o.reports_to_id == lead_user.pk:
                per[str(o)][0] += sum(1 for l in ls if l.next_follow_up < on)
        for o, ls in missing_by_owner.items():
            if o.reports_to_id == lead_user.pk:
                per[str(o)][1] += len(ls)
        per = {k: v for k, v in per.items() if v[0] or v[1]}
        if not per:
            continue
        total_over, total_missing = sum(v[0] for v in per.values()), sum(v[1] for v in per.values())
        title = f"Team follow-ups: {total_over} overdue, {total_missing} with no date"
        notify(lead_user, title, "; ".join(f"{k}: {v[0]} overdue, {v[1]} no date" for k, v in sorted(per.items()))[:380], url="/leads/", kind="LEAD", once_per_day=True)
        if lead_user.email and lead_user.email not in already:
            queue_email(to=lead_user.email, subject=title, heading="Follow-up discipline in your team", lines=["Please check with the people below."],
                        rows=[(k, f"{v[0]} overdue, {v[1]} without a follow-up date") for k, v in sorted(per.items())], action_url=site_url("/leads/"), action_label="Open lead dashboard",
                        email_type="LEAD_DIGEST")
            sent += 1
    return sent