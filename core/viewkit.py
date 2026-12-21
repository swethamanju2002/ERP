"""Tiny helpers that keep views short: table cells and a generic paginated table page."""
from django import forms
from django.shortcuts import render

from .forms import BootstrapFormMixin
from .utils import inr_format, paginate


def cell(text="", url=None, badge=None, cls=""):
    return {"t": "" if text is None else text, "url": url, "badge": badge, "cls": cls}


def money_cell(value, url=None, cls="text-end"):
    return cell(f"Rs. {inr_format(value)}", url, cls=cls)


class FilterForm(BootstrapFormMixin, forms.Form):
    """GET filter bar. Build with FilterForm.build(request, {name: field, ...})."""

    @classmethod
    def build(cls, data, fields):
        klass = type("DynamicFilterForm", (cls,), {n: f for n, f in fields.items()})
        return klass(data or None)


def render_table(request, *, title, columns, qs, row, filter_form=None, actions=(), breadcrumbs=(), per_page=20,
                 totals=None, empty="Nothing to show yet.", extra=None, template="partials/table_page.html", subtitle=""):
    page = paginate(request, qs, per_page)
    ctx = {"title": title, "subtitle": subtitle, "columns": columns, "page_obj": page, "rows": [row(o) for o in page.object_list],
           "filter_form": filter_form, "actions": actions, "breadcrumbs": breadcrumbs, "totals": totals or [], "empty": empty}
    ctx.update(extra or {})
    return render(request, template, ctx)


def action(label, url, cls="btn-outline-secondary", icon=""):
    return {"label": label, "url": url, "cls": cls, "icon": icon}


def form_page(request, form, *, title, submit="Save", breadcrumbs=(), cancel_url="", multipart=False, help_text="", extra=None, template="partials/form_page.html"):
    ctx = {"form": form, "title": title, "submit": submit, "breadcrumbs": breadcrumbs, "cancel_url": cancel_url, "multipart": multipart, "help_text": help_text,
           "is_edit": bool(getattr(getattr(form, "instance", None), "pk", None))}  # an edit form only enables its save button once something changed
    ctx.update(extra or {})
    return render(request, template, ctx)