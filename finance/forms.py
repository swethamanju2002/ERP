from django import forms

from core.documents import SecureFileField
from core.forms import BootstrapFormMixin
from core.utils import today

from .models import METHODS, Expense, ExpenseCategory, LedgerEntry

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


class PaymentReportForm(BootstrapFormMixin, forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    method = forms.ChoiceField(choices=METHODS)
    reference = forms.CharField(max_length=80, required=False, label="Transaction / payment reference")
    paid_on = forms.DateField(initial=today, widget=DATE(), label="Date received")
    proof = SecureFileField(required=False, label="Payment screenshot / proof (PNG/JPG/PDF)")

    def clean(self):
        d = super().clean()
        if d.get("method") and d["method"] != "CASH":
            if not d.get("reference"):
                self.add_error("reference", "A reference is required for non-cash payments.")
            if not d.get("proof"):
                self.add_error("proof", "Upload the payment proof.")
        return d


class ExpenseForm(BootstrapFormMixin, forms.ModelForm):
    receipt_file = SecureFileField(required=False, label="Receipt / screenshot (PNG/JPG/PDF)")

    class Meta:
        model = Expense
        fields = ["business", "expense_date", "category", "description", "amount", "method", "paid_by", "vendor", "reference", "reimbursable", "notes"]
        widgets = {"expense_date": DATE(), "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = ExpenseCategory.objects.filter(is_active=True)

    def clean_amount(self):
        a = self.cleaned_data["amount"]
        if a <= 0:
            raise forms.ValidationError("Amount must be greater than zero.")
        return a

    def clean_expense_date(self):
        d = self.cleaned_data["expense_date"]
        if d > today():
            raise forms.ValidationError("Expense date cannot be in the future.")
        return d


class CategoryForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ExpenseCategory
        fields = ["name", "monthly_budget", "is_active"]


class RefundForm(BootstrapFormMixin, forms.Form):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))
    method = forms.ChoiceField(choices=METHODS, initial="BANK_TRANSFER", label="Refund method")
    reference = forms.CharField(max_length=80, required=False, label="Refund reference")
    evidence = SecureFileField(required=False, label="Supporting evidence (PNG/JPG/PDF)")


class ManualEntryForm(BootstrapFormMixin, forms.Form):
    entry_type = forms.ChoiceField(choices=[(LedgerEntry.OTHER_INCOME, "Other income"), (LedgerEntry.ADJUSTMENT, "Authorized adjustment")])
    direction = forms.ChoiceField(choices=[("IN", "Inflow (+)"), ("OUT", "Outflow (-)")])
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)
    txn_date = forms.DateField(initial=today, widget=DATE(), label="Date")
    method = forms.ChoiceField(choices=[("", "-")] + METHODS, required=False)
    reference = forms.CharField(max_length=80, required=False)
    notes = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), label="Documented reason / source")
    evidence = SecureFileField(required=False)

    def clean(self):
        d = super().clean()
        if d.get("entry_type") == LedgerEntry.OTHER_INCOME and d.get("direction") == "OUT":
            self.add_error("direction", "Other income is an inflow. Use 'Authorized adjustment' for outflows.")
        return d