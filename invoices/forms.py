from decimal import Decimal

from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory

from core.forms import BootstrapFormMixin
from core.models import OrganizationSettings

from .models import Invoice, InvoiceItem


class InvoiceEditForm(BootstrapFormMixin, forms.ModelForm):
    """Manual editing of a DRAFT invoice. A reason is mandatory so every manual change is explained."""

    edit_reason = forms.CharField(max_length=255, label="Reason for manual edit", help_text="Required - recorded in the audit log.")

    class Meta:
        model = Invoice
        fields = ["bill_to_name", "bill_to_email", "bill_to_mobile", "due_date", "discount", "tax_percent", "notes", "terms", "edit_reason"]
        widgets = {"due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "notes": forms.Textarea(attrs={"rows": 2}),
                   "terms": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.org = OrganizationSettings.load()
        if not self.org.tax_enabled:
            self.fields.pop("tax_percent")
        else:
            self.fields["tax_percent"].help_text = f"{self.org.tax_label} % - only use rates confirmed by your tax adviser."

    def clean_discount(self):
        d = self.cleaned_data["discount"]
        if d < 0:
            raise forms.ValidationError("Discount cannot be negative.")
        return d

    def clean_tax_percent(self):
        t = self.cleaned_data["tax_percent"]
        if t < 0 or t > 100:
            raise forms.ValidationError("Enter a percentage between 0 and 100.")
        return t


class ItemFormSetBase(BaseInlineFormSet):
    def clean(self):
        super().clean()
        live = [f for f in self.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
        if not live:
            raise forms.ValidationError("An invoice needs at least one line item.")
        for f in live:
            if f.cleaned_data.get("amount") is not None and f.cleaned_data["amount"] < Decimal("0"):
                raise forms.ValidationError("Line amounts cannot be negative.")


ItemFormSet = inlineformset_factory(
    Invoice, InvoiceItem, formset=ItemFormSetBase, fields=["description", "amount"], extra=2, can_delete=True,
    widgets={"description": forms.TextInput(attrs={"class": "form-control"}), "amount": forms.NumberInput(attrs={"class": "form-control", "step": "0.01"})},
)
