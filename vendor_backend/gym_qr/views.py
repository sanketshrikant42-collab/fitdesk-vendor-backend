"""QR check-in endpoints.

Public (the member's phone, no sign-in):
  GET  /c/<token>                     the check-in page the QR opens
  POST /c/<token>/scan/ | identify/ | link/
  GET  /c/<token>/logo.png
  GET  /p/<code>                      'Link your phone' WhatsApp link
Staff (/api/v1/):
  gym/settings/qr/ (GET, POST owner) · gym/settings/qr/new-code/ (POST owner)
  qr/code.svg · qr/poster.pdf · qr/desk/
  qr/phones/<id>/approve|reject|remove/ · members/<id>/qr-phones/ · members/<id>/qr-link/
"""

import io

from django.http import HttpResponse
from django.shortcuts import redirect, render

from gym_accounts.api import ApiError, client_ip, endpoint, json_body, ok, staff_required
from gym_core import services as CS
from gym_core.models import GymSettings, Member, ShortLink

from . import services as S
from .models import MemberPhone, QrConfig


# --- public -------------------------------------------------------------------------------------

def scan_page(request, token):
    cfg = QrConfig.objects.select_related("client").filter(token=str(token)[:16]).first()
    gym = GymSettings.for_client(cfg.client) if cfg else None
    resp = render(request, "gym_qr/scan.html", {
        "token": token if cfg else "", "gym_name": gym.gym_name if gym else "FitDesk Pro",
        "has_logo": bool(gym and gym.logo), "geo": bool(cfg and cfg.geo_required and cfg.geo_lat is not None)})
    resp["Cache-Control"] = "no-store"
    resp["X-Robots-Tag"] = "noindex"
    return resp


@endpoint("POST")
def scan(request, token):
    return ok(S.scan(token, json_body(request)))


@endpoint("POST")
def identify(request, token):
    return ok(S.identify(token, json_body(request), client_ip(request)))


@endpoint("POST")
def link(request, token):
    return ok(S.link_phone(token, json_body(request)))


def public_logo(request, token):
    from gym_core.receipt import logo_bytes
    cfg = QrConfig.objects.select_related("client").filter(token=str(token)[:16], enabled=True).first()
    data = logo_bytes(GymSettings.for_client(cfg.client)) if cfg else None
    if not data:
        return HttpResponse(status=404)
    resp = HttpResponse(data, content_type="image/png")
    resp["Cache-Control"] = "public, max-age=3600"
    return resp


def phone_link(request, code):
    sl = ShortLink.objects.filter(code=str(code)[:12], kind=S.KIND_PHONE).select_related("client").first()
    cfg = QrConfig.objects.filter(client=sl.client).first() if sl else None
    if cfg is None:
        return render(request, "gym_qr/scan.html", {"token": "", "gym_name": "FitDesk Pro"}, status=404)
    return redirect(f"/c/{cfg.token}?link={sl.code}")


# --- QR image and poster --------------------------------------------------------------------------

def qr_drawing(url, size):
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.colors import HexColor
    w = QrCodeWidget(url, barLevel="Q", barBorder=0)
    w.barFillColor = HexColor("#14122B")
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    d.add(w)
    return d


@endpoint("GET")
@staff_required("attendance", "view")
def code_svg(request):
    from reportlab.graphics import renderSVG
    cfg = QrConfig.for_client(request.client)
    svg = renderSVG.drawToString(qr_drawing(f"{CS.public_base(request)}/c/{cfg.token}", 400))
    resp = HttpResponse(svg, content_type="image/svg+xml")
    resp["Cache-Control"] = "private, no-store"
    return resp


@endpoint("GET")
@staff_required("attendance", "view")
def poster_pdf(request):
    from reportlab.graphics import renderPDF
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    from gym_auto.pdf import BOLD, REG, SEMI, _register
    from gym_core.receipt import logo_bytes

    _register()
    cfg = QrConfig.for_client(request.client)
    gym = GymSettings.for_client(request.client)
    url = f"{CS.public_base(request)}/c/{cfg.token}"
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    ink, muted, accent = HexColor("#14122B"), HexColor("#5F5C78"), HexColor("#6D5DF6")
    c.setTitle(f"QR check-in poster - {gym.gym_name}")
    y = H - 90
    logo = logo_bytes(gym)
    if logo:
        c.drawImage(ImageReader(io.BytesIO(logo)), W / 2 - 32, y - 40, 64, 64, preserveAspectRatio=True, mask="auto")
        y -= 62
    c.setFillColor(ink)
    c.setFont(BOLD, 26)
    c.drawCentredString(W / 2, y - 10, gym.gym_name[:40])
    c.setFont(BOLD, 44)
    c.drawCentredString(W / 2, y - 80, "Scan to check in")
    c.setFillColor(muted)
    c.setFont(REG, 16)
    c.drawCentredString(W / 2, y - 110, "Open your phone camera and point it at the code")
    box, q = 330, 280
    bx, by = (W - box) / 2, y - 140 - box
    c.setStrokeColor(accent)
    c.setLineWidth(5)
    c.roundRect(bx, by, box, box, 28, stroke=1, fill=0)
    renderPDF.draw(qr_drawing(url, q), c, (W - q) / 2, by + (box - q) / 2)
    yy = by - 50
    c.setFillColor(ink)
    c.setFont(SEMI, 15)
    steps = ["1  Scan the code", "2  First time: type your mobile number", "3  You're checked in"]
    for s in steps:
        c.drawCentredString(W / 2, yy, s)
        yy -= 26
    c.setFillColor(muted)
    c.setFont(REG, 11)
    c.drawCentredString(W / 2, yy - 10, "No app needed. Works on any phone with a camera and internet.")
    c.setFont(REG, 9)
    c.drawCentredString(W / 2, 40, f"FitDesk Pro · {url}")
    c.showPage()
    c.save()
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="QR check-in poster - {gym.gym_name[:60]}.pdf"'
    return resp


# --- staff -------------------------------------------------------------------------------------------

def _owner(request):
    if request.staff.role != "owner":
        raise ApiError(403, "owner_only", "Only the owner can change QR check-in settings.")


@endpoint("GET", "POST")
@staff_required("attendance", "view")
def qr_settings(request):
    if request.method == "POST":
        _owner(request)
        cfg = S.update_config(request, json_body(request))
    else:
        cfg = QrConfig.for_client(request.client)
    return ok({"qr": S.config_json(cfg, CS.public_base(request))})


@endpoint("POST")
@staff_required("attendance", "view")
def qr_new_code(request):
    _owner(request)
    return ok({"qr": S.config_json(S.new_qr(request), CS.public_base(request))})


@endpoint("GET")
@staff_required("attendance", "view")
def desk(request):
    return ok(S.desk(request))


def _phone(request, phone_id):
    p = MemberPhone.objects.select_related("member").filter(client=request.client, pk=phone_id).first()
    if p is None:
        raise ApiError(404, "not_found", "Phone not found.")
    CS.require_member_in_scope(request.staff, p.member, "attendance")
    return p


@endpoint("POST")
@staff_required("attendance", "add")
def phone_approve(request, phone_id):
    p, checked = S.decide(request, _phone(request, phone_id), True)
    return ok({"phone": S.phone_json(p), "checked_in": checked})


@endpoint("POST")
@staff_required("attendance", "add")
def phone_reject(request, phone_id):
    p, _ = S.decide(request, _phone(request, phone_id), False)
    return ok({"phone": S.phone_json(p)})


@endpoint("POST")
@staff_required("attendance", "add")
def phone_remove(request, phone_id):
    return ok({"phone": S.phone_json(S.remove_phone(request, _phone(request, phone_id)))})


def _member(request, member_id):
    m = CS.get_in_gym(Member, request.client, member_id, "Member")
    CS.require_member_in_scope(request.staff, m, "attendance")
    return m


@endpoint("GET")
@staff_required("attendance", "view")
def member_phones(request, member_id):
    m = _member(request, member_id)
    qs = m.qr_phones.select_related("member", "decided_by").exclude(status=MemberPhone.REMOVED)
    return ok({"phones": [S.phone_json(p) for p in qs]})


@endpoint("POST")
@staff_required("attendance", "add")
def member_link(request, member_id):
    return ok(S.link_message(request, _member(request, member_id)))
