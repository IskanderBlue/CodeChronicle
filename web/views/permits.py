"""The permit that the reader uses: the bar, and the permits of an account.

A permit that is not saved lives in the browser (``static/js/permit.js``).  The
browser sends it with each request, and nothing about it goes into the session:
a session cookie takes an anonymous reader out of the page cache
(``web.http_cache``).  A saved permit is a row, and one row of an account is
selected, for each tab and each device.

A view that hears a new fact does not store it.  It answers with the
``permit-told`` event, and the script stores the permit where it came from.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accounts.access import may_save_permit
from core.models import SavedPermit, User
from corpus.permits import KINDS, Permit


@dataclass(frozen=True)
class CurrentPermit:
    """The permit of one request."""

    permit: Permit
    #: The row that it came from.  ``None``: the browser holds it.
    saved: int | None = None
    #: The request added a fact.
    changed: bool = False

    @property
    def query(self) -> str:
        """The permit as the start of a link that adds a fact."""
        parts = [("kind", self.permit.kind), ("a", self.permit.write())]
        if self.saved:
            parts.append(("saved", str(self.saved)))
        return urlencode(parts, safe=":,")

    def announce(self, response: HttpResponse) -> HttpResponse:
        """Tell the script about a new fact."""
        if self.changed:
            response["HX-Trigger"] = json.dumps({"permit-told": {
                "kind": self.permit.kind, "a": self.permit.write(),
                # Where the script stores it.  Empty: in the browser.
                "url": reverse("web:change_permit", args=[self.saved]) if self.saved else "",
            }})
        return response


def current_permit(request: HttpRequest, data: QueryDict) -> CurrentPermit:
    """The permit in the request, or else the selected one of the account."""
    saved: int | None = None
    said = data.dict()
    if "a" in said or "kind" in said:
        permit = _read(said)
        saved = int(str(said["saved"])) if str(said.get("saved", "")).isdecimal() else None
    else:
        row = _selected(request)
        permit = Permit.read(row.kind, row.facts) if row else Permit()
        saved = row.pk if row else None

    told = permit
    if said.get("set_kind") in KINDS:
        told = replace(told, kind=str(said["set_kind"]))
    told = told.told(str(said.get("set", "")))
    told = told.told(f"on.{said.get('day_kind')}:{said.get('day')}")
    return CurrentPermit(told, saved, told != permit)


def _read(said: Mapping[str, object]) -> Permit:
    return Permit.read(str(said.get("kind", "")), str(said.get("a", "")))


def _selected(request: HttpRequest) -> SavedPermit | None:
    if not request.user.is_authenticated:
        return None
    return SavedPermit.objects.filter(user=request.user, selected=True).first()


def _name_of(row: SavedPermit) -> str:
    return row.name or Permit.read(row.kind, row.facts).default_name


def save_context(request: HttpRequest, saved: int | None) -> dict[str, Any]:
    """What the "Save" control needs, in the bar and in the panel."""
    if not request.user.is_authenticated:
        return {"may_save": False, "saved_name": ""}
    rows = SavedPermit.objects.filter(user=request.user)
    row = next((row for row in rows if row.pk == saved), None)
    return {
        "may_save": may_save_permit(request.user, len(rows)),
        "saved_name": _name_of(row) if row else "",
    }


@never_cache
@require_GET
def permit_bar(request: HttpRequest) -> HttpResponse:
    """The bar.  HTMX fragment, and empty when there is no permit to show.

    The browser sends its own permit when it has one, and ``active=0`` when the
    reader does not use it now.
    """
    in_browser = "a" in request.GET and "saved" not in request.GET
    active = in_browser and request.GET.get("active") != "0"
    if "set" in request.GET or "day" in request.GET:
        # The script stores the new fact, and then loads the bar again.
        return current_permit(request, request.GET).announce(HttpResponse(status=204))

    rows: list[SavedPermit] = []
    if request.user.is_authenticated:
        rows = list(SavedPermit.objects.filter(user=request.user))
    selected = None if active else next((row for row in rows if row.selected), None)
    if not (rows or in_browser):
        return HttpResponse("")
    if active:
        current = CurrentPermit(_read(request.GET.dict()))
    elif selected:
        current = CurrentPermit(Permit.read(selected.kind, selected.facts), selected.pk)
    else:
        current = CurrentPermit(Permit())
    context: dict[str, Any] = {
        "permit": current.permit,
        "permit_query": current.query,
        "in_browser": in_browser,
        "active": active,
        "selected": selected,
        "selected_name": _name_of(selected) if selected else "",
        "saved_permits": [
            {"pk": row.pk, "name": _name_of(row)} for row in rows
        ],
        "may_save": request.user.is_authenticated and may_save_permit(request.user, len(rows)),
    }
    return render(request, "partials/_permit_bar.html", context)


def _changed(**detail: Any) -> HttpResponse:
    """No content.  The script loads the bar and the lines again."""
    return HttpResponse(
        status=204, headers={"HX-Trigger": json.dumps({"permit-changed": detail})}
    )


def _posted_name(request: HttpRequest, permit: Permit) -> str:
    """The name that the reader wrote.  Empty when the field kept the default.

    An empty name follows the facts, and a stored default would not.
    """
    name = request.POST.get("name", "").strip()[: SavedPermit.MAX_NAME]
    return "" if name == permit.default_name else name


@login_required
@require_POST
def save_permit(request: HttpRequest) -> HttpResponse:
    """Move the permit of the browser to the account, and select it."""
    user = cast(User, request.user)
    with transaction.atomic():
        # The lock keeps two clicks from saving two permits on a free account.
        User.objects.select_for_update().get(pk=user.pk)
        rows = SavedPermit.objects.filter(user=user)
        if not may_save_permit(user, rows.count()):
            return HttpResponse(status=204, headers={"HX-Redirect": reverse("web:pricing")})
        rows.filter(selected=True).update(selected=False)
        permit = _read(request.POST.dict())
        SavedPermit.objects.create(
            user=user, selected=True, name=_posted_name(request, permit),
            kind=permit.kind, facts=permit.write(),
        )
    return _changed(forget=True)


@login_required
@require_POST
def select_permit(request: HttpRequest) -> HttpResponse:
    """Use one of the saved permits, or none."""
    user = cast(User, request.user)
    chosen = request.POST.get("pk", "")
    with transaction.atomic():
        rows = SavedPermit.objects.filter(user=user)
        rows.filter(selected=True).update(selected=False)
        if chosen.isdecimal():
            rows.filter(pk=int(chosen)).update(selected=True)
    return _changed()


@login_required
@require_POST
def change_permit(request: HttpRequest, pk: int) -> HttpResponse:
    """Store a new name, or new facts."""
    row = get_object_or_404(SavedPermit, pk=pk, user=cast(User, request.user))
    if "name" in request.POST:
        row.name = _posted_name(request, Permit.read(row.kind, row.facts))
    if "a" in request.POST:
        permit = _read(request.POST.dict())
        row.kind, row.facts = permit.kind, permit.write()
    row.save()
    return _changed()


@login_required
@require_POST
def delete_permit(request: HttpRequest, pk: int) -> HttpResponse:
    get_object_or_404(SavedPermit, pk=pk, user=cast(User, request.user)).delete()
    return _changed()
