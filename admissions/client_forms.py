import re

from django import forms

from core.documents import SecureFileField
from core.forms import BootstrapFormMixin
from core.utils import D, today

from .models import Client, normalize_mobile

GST_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


class ClientForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Client
        fields = ["kind", "name", "contact_person", "email", "mobile", "alt_mobile", "address", "city", "gst_number", "service_type", "project_title", "project_description",
                  "project_value", "advance_amount", "payment_method", "payment_reference", "payment_date", "start_date", "expected_end_date", "emi_applicable", "emi_installments", "emi_frequency", "emi_first_due", "notes"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2}), "project_description": forms.Textarea(attrs={"rows": 3}), "notes": forms.Textarea(attrs={"rows": 2}),
                   "payment_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "expected_end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "emi_first_due": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payment_method"].required = False
        self.fields["emi_installments"].required = False
        self.fields["emi_installments"].min_value = 2
        self.fields["emi_frequency"].required = False
        self.fields["advance_amount"].help_text = "Money the client has already paid. It is only a claim until the Founder / Finance verifies it."
        self.fields["payment_reference"].help_text = "Cash: optional. Every other method: transaction reference required."
        self.fields["gst_number"].help_text = "Optional - 15 characters, e.g. 33ABCDE1234F1Z5."

    def clean_mobile(self):
        return normalize_mobile(self.cleaned_data.get("mobile"))

    def clean_alt_mobile(self):
        v = normalize_mobile(self.cleaned_data.get("alt_mobile"))
        if v and not re.match(r"^[6-9]\d{9}$", v):
            raise forms.ValidationError("Enter a valid 10-digit Indian mobile number.")
        return v

    def clean_gst_number(self):
        v = (self.cleaned_data.get("gst_number") or "").strip().upper()
        if v and not GST_RE.match(v):
            raise forms.ValidationError("Enter a valid 15-character GST number.")
        return v

    def clean(self):
        d = super().clean()
        d["emi_frequency"] = d.get("emi_frequency") or "MONTHLY"
        d["emi_installments"] = d.get("emi_installments") or 3
        value, adv = D(d.get("project_value") or 0), D(d.get("advance_amount") or 0)
        if d.get("project_value") is not None and value <= 0:
            self.add_error("project_value", "Project value must be more than zero.")
        if adv > value:
            self.add_error("advance_amount", "The advance cannot be more than the project value.")
        if adv > 0:
            if not d.get("payment_method"):
                self.add_error("payment_method", "Select the payment method for the advance.")
            elif d["payment_method"] != "CASH" and not (d.get("payment_reference") or "").strip():
                self.add_error("payment_reference", "A transaction reference is required for non-cash payments.")
            if not d.get("payment_date"):
                self.add_error("payment_date", "Enter the date the advance was received.")
        if d.get("emi_applicable"):
            if value - adv <= 0:
                self.add_error("emi_applicable", "No balance remains after the advance, so instalments are not possible.")
            n = d.get("emi_installments")
            if not n or not 2 <= n <= 12:
                self.add_error("emi_installments", "Enter 2 to 12 instalments.")
            if not d.get("emi_first_due"):
                self.add_error("emi_first_due", "Enter the first instalment due date.")
            elif d["emi_first_due"] < today():
                self.add_error("emi_first_due", "The first due date cannot be in the past.")
        if d.get("payment_date") and d["payment_date"] > today():
            self.add_error("payment_date", "The payment date cannot be in the future.")
        if d.get("start_date") and d.get("expected_end_date") and d["expected_end_date"] < d["start_date"]:
            self.add_error("expected_end_date", "The end date cannot be before the start date.")
        if not d.get("emi_applicable"):
            d["emi_first_due"] = None
        # the same company / person must not be added twice
        others = Client.objects.exclude(status=Client.CANCELLED).exclude(pk=self.instance.pk)
        for field, label in (("mobile", "mobile number"), ("email", "email")):
            v = d.get(field)
            clash = others.filter(**{f"{field}__iexact": v}).first() if v else None
            if clash:
                self.add_error(field, f"This {label} already belongs to client {clash.client_code} ({clash.name}).")
        return d


class ClientPaymentForm(BootstrapFormMixin, forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    method = forms.ChoiceField(choices=Client.METHODS)
    reference = forms.CharField(max_length=80, required=False, label="Transaction / payment reference")
    paid_on = forms.DateField(initial=today, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), label="Date received")
    proof = SecureFileField(required=False, label="Payment screenshot / proof (PNG/JPG/PDF)")

    def clean_paid_on(self):
        v = self.cleaned_data["paid_on"]
        if v > today():
            raise forms.ValidationError("The payment date cannot be in the future.")
        return v

    def clean(self):
        d = super().clean()
        if d.get("method") and d["method"] != "CASH":
            if not d.get("reference"):
                self.add_error("reference", "A reference is required for non-cash payments.")
            if not d.get("proof"):
                self.add_error("proof", "Upload the payment proof.")
        return d