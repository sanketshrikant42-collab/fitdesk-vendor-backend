"""Free trial: public request endpoint, setup link, and the control panel page."""

from django.contrib import messages
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from control_panel.views import _pop_reveal, _reveal, nav_badges, owner_required, wa_link
from gym_accounts.api import client_ip, endpoint, json_body, ok

from . import services as S
from .models import KEEP_DAYS, TrialRequest


# --- public ---------------------------------------------------------------------------------------

@endpoint("POST")
def request_trial(request):
    req, new = S.submit(json_body(request), client_ip(request))
    return ok({"request": {"gym_name": req.gym_name, "owner_name": req.owner_name.split(" ")[0]}, "new": new})


def setup_short(request, code):
    data = S.resolve_setup(code)
    if not data:
        return redirect("/app/?setup_link=expired")
    return HttpResponseRedirect(f"/app/#setup={data}")


# --- control panel -------------------------------------------------------------------------------

TABS = [("waiting", "Waiting"), ("active", "On trial"), ("ended", "Trial ended"), ("delete", "Ready to delete"),
        ("bought", "Bought"), ("declined", "Declined")]


def _rows():
    t = S.today()
    rows = {k: [] for k, _ in TABS}
    for r in TrialRequest.objects.select_related("client").all():
        lic = r.client.current_license if r.client_id else None
        x = {"r": r, "lic": lic, "wa": wa_link(r.phone, f"Hi {r.owner_name.split(' ')[0]}, this is Crestline Technologies about your FitDesk Pro trial for {r.gym_name}."),
             "days_left": (lic.expiry_date - t).days if lic else None}
        if r.status == TrialRequest.WAITING:
            rows["waiting"].append(x)
        elif r.status == TrialRequest.DECLINED:
            rows["declined"].append(x)
        elif r.converted_at:
            rows["bought"].append(x)
        elif r.data_deleted_at or lic is None:
            continue
        elif lic.expiry_date >= t:
            rows["active"].append(x)
        else:
            x["delete_on"] = lic.expiry_date + timezone.timedelta(days=KEEP_DAYS)
            rows["delete" if x["delete_on"] <= t else "ended"].append(x)
    return rows


def trial_badges():
    return {"waiting": TrialRequest.objects.filter(status=TrialRequest.WAITING).count(),
            "delete": len(S.due_for_deletion())}


@owner_required
def trials_view(request):
    rows = _rows()
    tab = request.GET.get("tab") or ("waiting" if rows["waiting"] or not rows["delete"] else "delete")
    if tab not in dict(TABS):
        tab = "waiting"
    rev = _pop_reveal(request)
    if rev and rev.get("what") != "trial":
        _reveal(request, **rev)             # not ours: leave it for the gym page
        rev = None
    return render(request, "gym_trial/trials.html", {
        "nav": "trials", "badges": nav_badges(), "tabs": [(k, l, len(rows[k])) for k, l in TABS], "tab": tab,
        "rows": rows[tab], "rev": rev, "keep_days": KEEP_DAYS})


@owner_required
@require_POST
def trial_action(request, req_id):
    r = get_object_or_404(TrialRequest, pk=req_id)
    act, who = request.POST.get("act"), request.user.username
    try:
        if act == "approve":
            c, lic, code = S.approve(r, who)
            link = S.setup_link(c, lic.key, code)
            text = S.handover_text(r, lic, code, link)
            _reveal(request, what="trial", gym=r.gym_name, client_id=c.id, code=code, key=lic.key,
                    ends=lic.expiry_date.strftime("%d %b %Y"), wa=wa_link(r.phone, text), text=text)
            messages.success(request, f"Trial approved: {r.gym_name}. Now send the owner their setup link on WhatsApp.")
            return redirect("/control/trials/?tab=active")
        if act == "decline":
            S.decline(r, who)
            messages.success(request, f"Declined: {r.gym_name}.")
        elif act == "extend":
            lic = S.extend(r, who)
            messages.success(request, f"Trial extended by 7 days: {r.gym_name} now runs until {lic.expiry_date:%d %b %Y}.")
        elif act == "delete":
            if (request.POST.get("confirm") or "").strip().lower() != r.gym_name.strip().lower():
                messages.error(request, "Type the gym's name exactly to delete its data.")
            else:
                messages.success(request, f"Deleted all data of {S.delete_data(r, who)}.")
        elif act == "note":
            r.note = (request.POST.get("note") or "")[:2000]
            r.save(update_fields=["note"])
            messages.success(request, "Note saved.")
        else:
            messages.error(request, "Unknown action.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(f"/control/trials/?tab={request.POST.get('tab') or 'waiting'}")
