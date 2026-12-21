from decimal import Decimal

from django import forms
from django.db import transaction
from django.db.models import Q

from core.audit import log_audit
from core.documents import SecureFileField, save_document
from core.forms import BootstrapFormMixin
from core.models import OrganizationSettings, UploadedDocument
from core.utils import D, today

from .models import Admission, Course, Student, normalize_mobile, validate_mobile

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


class CourseForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Course
        fields = ["name", "category", "description", "standard_fee", "duration_days", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class AdmissionForm(BootstrapFormMixin, forms.Form):
    """Student registration + course/fee + initial payment + EMI proposal, submitted by a BDE."""

    full_name = forms.CharField(max_length=150)
    email = forms.EmailField()
    mobile = forms.CharField(max_length=20, help_text="10-digit Indian mobile number")
    alt_mobile = forms.CharField(max_length=20, required=False, label="Alternate mobile")
    course = forms.ModelChoiceField(Course.objects.none())
    batch_name = forms.CharField(max_length=80, required=False)
    admission_date = forms.DateField(initial=today, widget=DATE())
    start_date = forms.DateField(required=False, widget=DATE(), label="Course start date")
    end_date = forms.DateField(required=False, widget=DATE(), label="Course end date")
    discount_amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0, initial=0, required=False)
    discount_reason = forms.CharField(required=False, max_length=200, help_text="Required when the discount is above the permitted limit.")
    initial_amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0, initial=0, label="Initial amount received from student")
    payment_method = forms.ChoiceField(choices=[("", "---------")] + Admission.METHODS, required=False)
    payment_reference = forms.CharField(max_length=80, required=False, label="Transaction / payment reference", help_text="Optional for Cash. Required for every other payment method.")
    payment_date = forms.DateField(required=False, widget=DATE(), label="Payment date")
    payment_proof = SecureFileField(required=False, label="Payment screenshot (optional)", help_text="PNG, JPG or PDF. Optional for every payment method.")
    emi_applicable = forms.BooleanField(required=False, label="Balance will be paid in EMI installments")
    emi_installments = forms.IntegerField(min_value=2, max_value=12, initial=3, required=False, label="Number of installments")
    emi_frequency = forms.ChoiceField(choices=Admission.FREQUENCIES, initial=Admission.MONTHLY, required=False)
    emi_first_due = forms.DateField(required=False, widget=DATE(), label="First installment due date")
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), label="Internal notes")

    def __init__(self, *args, user=None, instance=None, **kwargs):
        self.user, self.instance = user, instance
        super().__init__(*args, **kwargs)
        self.org = OrganizationSettings.load()
        self.fields["course"].queryset = Course.objects.filter(Q(is_active=True) | Q(pk=instance.course_id if instance else None))
        if instance and not self.is_bound:
            st = instance.student
            self.initial.update({
                "full_name": st.full_name, "email": st.email, "mobile": st.mobile, "alt_mobile": st.alt_mobile, "course": instance.course_id,
                "batch_name": instance.batch_name, "admission_date": instance.admission_date, "start_date": instance.start_date, "end_date": instance.end_date,
                "discount_amount": instance.discount_amount, "initial_amount": instance.initial_amount, "payment_method": instance.payment_method,
                "payment_reference": instance.payment_reference, "payment_date": instance.payment_date, "emi_applicable": instance.emi_applicable,
                "emi_installments": instance.emi_installments, "emi_frequency": instance.emi_frequency, "emi_first_due": instance.emi_first_due, "notes": instance.notes,
            })

    @property
    def submitting(self):
        return self.data.get("action") == "submit"

    def clean_mobile(self):
        m = normalize_mobile(self.cleaned_data["mobile"])
        validate_mobile(m)
        return m

    def clean_alt_mobile(self):
        m = self.cleaned_data.get("alt_mobile", "")
        if not m:
            return ""
        m = normalize_mobile(m)
        validate_mobile(m)
        return m

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean(self):
        d = super().clean()
        course = d.get("course")
        if not course:
            return d
        original = self.instance.original_fee if self.instance and self.instance.course_id == course.pk else course.standard_fee
        discount, initial = D(d.get("discount_amount")), D(d.get("initial_amount"))
        d["original_fee"], d["discount_amount"], d["initial_amount"] = original, discount, initial
        if discount > original:
            self.add_error("discount_amount", "Discount cannot exceed the course fee.")
            return d
        final = original - discount
        d["final_fee"] = final
        if initial > final:
            self.add_error("initial_amount", "The initial amount cannot be more than the final fee.")
        pct = (discount / original * 100) if original else Decimal(0)
        if pct > D(self.org.max_discount_percent) and not d.get("discount_reason"):
            self.add_error("discount_reason", f"Discount is {pct.quantize(Decimal('0.01'))}% (limit {self.org.max_discount_percent}%): give a reason - the Founder must authorize it.")
        if d.get("start_date") and d.get("end_date") and d["end_date"] < d["start_date"]:
            self.add_error("end_date", "End date cannot be before the start date.")
        email, mobile = d.get("email"), d.get("mobile")
        if email and mobile:
            dup = Admission.objects.filter(Q(student__email__iexact=email) | Q(student__mobile=mobile), course=course, status__in=Admission.OPEN_STATUSES)
            if self.instance:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                raise forms.ValidationError("Duplicate admission: this student (same email or mobile) already has a live admission for this course.")
        method, ref = d.get("payment_method"), (d.get("payment_reference") or "").strip()
        d["payment_reference"] = ref
        if ref and method:
            from finance.models import Payment

            clash = Payment.objects.filter(method=method, reference=ref, status__in=["REPORTED", "VERIFIED"])
            if self.instance:
                clash = clash.exclude(admission=self.instance, status="REPORTED", is_initial=True)
            if clash.exists():
                self.add_error("payment_reference", "This payment reference was already submitted - duplicate payments are not allowed.")
        if self.submitting:
            if initial > 0:
                if not method:
                    self.add_error("payment_method", "Select the payment method.")
                if method and method != "CASH" and not ref:
                    self.add_error("payment_reference", "A reference is required for non-cash payments.")
            if d.get("emi_applicable"):
                if final - initial <= 0:
                    self.add_error("emi_applicable", "No balance remains, so EMI is not possible.")
                if not d.get("emi_installments"):
                    self.add_error("emi_installments", "Enter the number of installments.")
                if not d.get("emi_first_due"):
                    self.add_error("emi_first_due", "Enter the first installment due date.")
                elif d["emi_first_due"] < (d.get("admission_date") or today()):
                    self.add_error("emi_first_due", "First due date cannot be before the admission date.")
        return d

    @transaction.atomic
    def save(self):
        d = self.cleaned_data
        student = Student.objects.filter(email__iexact=d["email"]).first()
        if student is None:
            student = Student(email=d["email"])
        changed = {k: (getattr(student, k), d[k]) for k in ("full_name", "mobile", "alt_mobile") if student.pk and getattr(student, k) != d[k]}
        student.full_name, student.mobile, student.alt_mobile = d["full_name"], d["mobile"], d.get("alt_mobile", "")
        student.save()
        if changed:
            log_audit("STUDENT_CONTACT_UPDATED", actor=self.user, obj=student, previous={k: v[0] for k, v in changed.items()}, new={k: v[1] for k, v in changed.items()})
        adm = self.instance or Admission(bde=self.user, status=Admission.DRAFT)
        adm.student, adm.course = student, d["course"]
        adm.course_name, adm.course_category = d["course"].name, d["course"].category
        adm.batch_name, adm.admission_date = d.get("batch_name", ""), d["admission_date"]
        adm.start_date, adm.end_date = d.get("start_date"), d.get("end_date")
        adm.original_fee, adm.discount_amount, adm.initial_amount = d["original_fee"], d["discount_amount"], d["initial_amount"]
        adm.payment_method, adm.payment_reference, adm.payment_date = d.get("payment_method") or "", d["payment_reference"], d.get("payment_date")
        adm.emi_applicable = bool(d.get("emi_applicable"))
        adm.emi_installments = d.get("emi_installments") or 3
        adm.emi_frequency = d.get("emi_frequency") or Admission.MONTHLY
        adm.emi_first_due = d.get("emi_first_due") if adm.emi_applicable else None
        notes = d.get("notes", "")
        if d.get("discount_reason") and d["discount_reason"] not in notes:
            notes = f"{notes}\nDiscount reason: {d['discount_reason']}".strip()
        adm.notes = notes
        f = d.get("payment_proof")
        if f:
            adm.payment_proof = save_document(f, UploadedDocument.PAYMENT_PROOF, self.user)
        adm.save()
        log_audit("ADMISSION_SAVED", actor=self.user, obj=adm, new={"course": adm.course_name, "fee": adm.final_fee, "initial": adm.initial_amount, "status": adm.status})
        return adm