from django import forms

from .models import OrganizationSettings


class BootstrapFormMixin:
    """Adds Bootstrap 5 classes to every widget."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            w = field.widget
            # Every date / time field gets the browser's calendar / clock picker, whichever form it belongs to.
            if isinstance(field, forms.DateTimeField) and isinstance(w, forms.DateTimeInput):
                w.input_type, w.format = "datetime-local", "%Y-%m-%dT%H:%M"
                field.input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"]
            elif isinstance(field, forms.DateField) and isinstance(w, forms.DateInput):
                w.input_type, w.format = "date", "%Y-%m-%d"
                w.attrs.setdefault("min", "1900-01-01")
                w.attrs.setdefault("max", "2100-12-31")
            elif isinstance(field, forms.TimeField) and isinstance(w, forms.TimeInput):
                w.input_type, w.format = "time", "%H:%M"
            if isinstance(w, forms.CheckboxSelectMultiple):
                w.attrs["class"] = (w.attrs.get("class", "") + " form-check-input").strip()
            elif isinstance(w, forms.CheckboxInput):
                w.attrs["class"] = (w.attrs.get("class", "") + " form-check-input").strip()
            elif isinstance(w, (forms.Select, forms.SelectMultiple)):
                w.attrs["class"] = (w.attrs.get("class", "") + " form-select").strip()
            elif isinstance(w, forms.FileInput):
                w.attrs["class"] = (w.attrs.get("class", "") + " form-control").strip()
            else:
                w.attrs["class"] = (w.attrs.get("class", "") + " form-control").strip()

    def clean(self):
        data = super().clean()
        for name, field in self.fields.items():  # catches typos such as year 0202 / 20255 that browsers sometimes let through
            val = (data or {}).get(name)
            if isinstance(field, forms.DateField) and not isinstance(field, forms.DateTimeField) and hasattr(val, "year") and not 1900 <= val.year <= 2100:
                self.add_error(name, "Enter a valid date between the years 1900 and 2100.")
        return data


def _csv_ints(value, label):
    parts = [p.strip() for p in value.split(",") if p.strip()]
    if not parts or not all(p.isdigit() and 0 <= int(p) <= 90 for p in parts):
        raise forms.ValidationError(f"{label}: enter whole numbers 0-90 separated by commas, e.g. 3,1,0")
    return ",".join(str(int(p)) for p in parts)


class OrganizationForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = OrganizationSettings
        fields = ["org_name", "address", "phone", "official_email", "admin_email", "website", "registration_note", "signatory_name", "signatory_title"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


class PaymentTaxForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = OrganizationSettings
        fields = ["tax_enabled", "tax_label", "tax_registration_number", "default_tax_percent", "invoice_prefix", "invoice_terms",
                  "max_discount_percent", "require_receipt_confirmation"]
        widgets = {"invoice_terms": forms.Textarea(attrs={"rows": 5})}

    def clean(self):
        data = super().clean()
        if data.get("tax_enabled") and not data.get("tax_registration_number"):
            self.add_error("tax_registration_number", "Enter your registration number when tax is enabled (it is printed on documents).")
        return data


class SystemSettingsForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = OrganizationSettings
        fields = ["reminder_days_before", "overdue_reminder_days_after", "remind_during_verification", "target_warning_days",
                  "monthly_archive_enabled", "expense_manager_required", "expense_founder_required"]

    def clean_reminder_days_before(self):
        return _csv_ints(self.cleaned_data["reminder_days_before"], "Reminder days before")

    def clean_overdue_reminder_days_after(self):
        return _csv_ints(self.cleaned_data["overdue_reminder_days_after"], "Overdue reminder days after")


class EmailConfigForm(BootstrapFormMixin, forms.ModelForm):
    """SMTP credentials stay in environment variables (never in the database); this form holds routing addresses."""

    class Meta:
        model = OrganizationSettings
        fields = ["admin_email", "official_email", "tech_admin_email"]