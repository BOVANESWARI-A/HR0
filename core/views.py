from functools import wraps
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
import re
import ast
import json
import base64
from copy import deepcopy
import ipaddress
from urllib.request import Request as UrlRequest, urlopen
from django.http import JsonResponse
from collections import defaultdict



from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core import signing
from django.core.mail import send_mail, EmailMessage
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404, JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme


from .models import (
    AgentClient,
    AgentHRClient,
    HROnboardingForm,
    HROnboardingDocument,
    AppSetting,
    CandidateDocument,
    Company,
    ApplicationFile,
    Candidate,
    EmailLog,
    Feedback,
    Invitation,
    AccountInvitation,
    JobApplication,
    Notification,
    Subscription,
    UserProfile,
    EmploymentHistory,
    ApplicationAccessRequest,
    AuditTrail,
)

User = get_user_model()

ROLE_GROUPS = {
    "candidate": {"candidate", "Candidate"},
    "agent": {"agent", "Agent"},
    "hr": {"hr", "HR"},
    "administration": {"administration", "Administration", "admin", "Admin"},
}

APPLICATION_SECTIONS = {
    "personal_information",
    "iq_test",
    "consent",
    "documents",
    "employment_expectations",
    "reference",
    "declaration",
    "employment_history",
    "education",
    "general_information",
    "background_check",
    "general_assignment",
    "pdpa_consent",
}

IGNORED_POST_FIELDS = {"csrfmiddlewaretoken", "section", "save_section", "next", "final_submit"}

ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".jpg", ".jpeg", ".png", ".webp"
}
MAX_UPLOAD_SIZE = 1 * 1024 * 1024


def normalize_person_name(value):
    """Return one clean candidate name, including for legacy list strings."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        values = []
        for item in value:
            item = normalize_person_name(item)
            if item and item not in values:
                values.append(item)
        return " ".join(values).strip()
    text = str(value).strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, (list, tuple, set)):
                return normalize_person_name(parsed)
        except (ValueError, SyntaxError):
            pass
    return " ".join(text.split())


def get_role(user):
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser:
        return "administration"
    groups = set(user.groups.values_list("name", flat=True))
    for role in ("administration", "hr", "agent", "candidate"):
        if groups.intersection(ROLE_GROUPS[role]):
            return role
    if user.is_staff:
        return "hr"
    return "candidate"


def _users_for_role(role):
    names = ROLE_GROUPS.get(role, set())
    users = list(User.objects.filter(groups__name__in=names).distinct())
    if role == "hr":
        # get_role() also treats staff users without a group as HR.
        users.extend(
            User.objects.filter(is_staff=True)
            .exclude(is_superuser=True)
            .exclude(groups__name__in=ROLE_GROUPS["administration"])
        )
    if role == "administration":
        users.extend(User.objects.filter(is_superuser=True))
    unique = {}
    for user in users:
        unique[user.pk] = user
    return list(unique.values())


def _notify_users(users, title, message, application=None, target_url=""):
    seen = set()
    for user in users:
        if not user or not user.is_authenticated or user.pk in seen:
            continue
        seen.add(user.pk)
        resolved_url = target_url or ""
        if application and resolved_url and resolved_url.startswith("/"):
            separator = "&" if "?" in resolved_url else "?"
            resolved_url = f"{resolved_url}{separator}highlight={application.pk}#application-{application.pk}"
        Notification.objects.create(
            recipient=user,
            title=title,
            message=message,
            application=application,
            target_url=resolved_url,
        )


def _notify_role(role, title, message, application=None, target_url=""):
    _notify_users(_users_for_role(role), title, message, application, target_url)


def _hr_users_for_company(company):
    """Return HR users assigned to this company only.

    A candidate can have applications for multiple companies, while each HR
    account is restricted to the company assigned in UserProfile.
    """
    if not company:
        return []
    users = []
    company_key = company.name.strip().casefold()
    for user in _users_for_role("hr"):
        profile = UserProfile.objects.filter(user=user).first()
        profile_company = (profile.company_name if profile else "").strip().casefold()
        if profile_company and profile_company == company_key:
            users.append(user)
        elif not profile_company:
            expected_type = "insitemy" if company_key == "insitemy" else "macro_kiosk"
            profile_type = profile.application_type if profile else "macro_kiosk"
            if profile_type == expected_type and company_key in {"insitemy", "macro kiosk"}:
                users.append(user)
    return users


def _forward_hr_email(app, agent):
    users = [user for user in _hr_users_for_company(app.company) if user.is_active and user.email.strip()]
    approved_ids = set(AgentHRClient.objects.filter(agent=agent, status="approved").values_list("hr_user_id", flat=True))
    approved = {user.email.strip().lower() for user in users if user.pk in approved_ids}
    if len(approved) == 1:
        return approved.pop()
    emails = {user.email.strip().lower() for user in users}
    if len(emails) == 1:
        return emails.pop()
    return (app.company.email or "").strip().lower() if not emails else ""


def _notify_hr_company(company, title, message, application=None, target_url=""):
    _notify_users(_hr_users_for_company(company), title, message, application, target_url)


def _notify_candidate(candidate, title, message, application=None, target_url=""):
    user = getattr(candidate, "user", None) if candidate else None
    if user:
        _notify_users([user], title, message, application, target_url)


def _notify_candidate_agents(candidate, title, message, application=None, target_url=""):
    if not candidate:
        return
    users = User.objects.filter(agent_clients__candidate=candidate).distinct()
    _notify_users(users, title, message, application, target_url)


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return (request.META.get("REMOTE_ADDR") or "").strip()


def _ip_location(ip_address):
    if not ip_address:
        return "Unknown"
    try:
        ip = ipaddress.ip_address(ip_address)
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local:
            return "Local / private network"
    except ValueError:
        return "Unknown"

    try:
        req = UrlRequest(
            f"https://ipapi.co/{ip_address}/json/",
            headers={"User-Agent": "Stalwart-Django-Audit/1.0"},
        )
        with urlopen(req, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        parts = [payload.get("city"), payload.get("region"), payload.get("country_name")]
        location = ", ".join(str(part).strip() for part in parts if part)
        return location or "Unknown"
    except Exception:
        return "Unknown"


def _record_hr_audit(request, app, action):
    if get_role(request.user) != "hr":
        return None
    ip_address = _client_ip(request)
    location = _ip_location(ip_address)
    return AuditTrail.objects.create(
        application=app,
        user=request.user,
        action=action,
        ip_address=ip_address or None,
        location=location,
    )


def _record_agent_audit(request, app, action):
    """Save an agent view or download. Other audit actions stay unchanged."""
    if get_role(request.user) != "agent":
        return None
    ip_address = _client_ip(request)
    location = _ip_location(ip_address)
    return AuditTrail.objects.create(
        application=app,
        user=request.user,
        action=action,
        ip_address=ip_address or None,
        location=location,
    )

def get_insitemy_company():
    return get_object_or_404(
        Company,
        name__iexact="InsiteMy",
        is_active=True,
    )


def get_macro_kiosk_company():
    return get_object_or_404(
        Company,
        name__iexact="Macro Kiosk",
        is_active=True,
    )


def application_type_for_company_name(company_name):
    key = re.sub(r"[^a-z0-9]", "", str(company_name or "").casefold())
    if "insite" in key:
        return "insitemy"
    if "tecforte" in key:
        return "tecforte"
    if "raddish" in key:
        return "raddish"
    if "nevigate" in key or "nevigateglobalnetwork" in key:
        return "nevigate"
    if "macro" in key or "kiosk" in key:
        return "macro_kiosk"
    return ""


def user_application_type(user):
    if not user or not user.is_authenticated:
        return None
    if get_role(user) == "hr":
        profile, _ = UserProfile.objects.get_or_create(user=user)
        inferred = application_type_for_company_name(profile.company_name)
        return inferred or profile.application_type or "macro_kiosk"
    return None

def hr_company_ids_for_user(user):
    """
    Return all active Company IDs representing the HR user's company.
    Supports legacy names such as MacroKiosk and Macro Kiosk.
    """
    profile = UserProfile.objects.filter(user=user).first()

    profile_name = (
        profile.company_name if profile else ""
    ).strip()

    application_type = (
        profile.application_type if profile else "macro_kiosk"
    ) or "macro_kiosk"

    profile_key = re.sub(
        r"[^a-z0-9]", "", profile_name.casefold()
    )

    if profile_key == "insitemy":
        canonical_key = "insitemy"
    elif profile_key in {"macrokiosk", "macro", "kiosk"}:
        canonical_key = "macrokiosk"
    elif profile_key in {"tecforte", "tecfortesdnbhd"}:
        canonical_key = "tecforte"
    elif "raddish" in profile_key:
        canonical_key = "raddish"
    elif "nevigate" in profile_key or "nevigateglobalnetwork" in profile_key:
        canonical_key = "nevigate"
    else:
        canonical_key = (
            application_type
            if application_type in {"insitemy", "macro_kiosk", "tecforte", "raddish", "nevigate"}
            else "macro_kiosk"
        )

    ids = []

    for company in Company.objects.filter(
        is_active=True
    ).only("id", "name"):

        company_key = re.sub(
            r"[^a-z0-9]",
            "",
            (company.name or "").casefold()
        )

        if (
            canonical_key == "insitemy"
            and company_key == "insitemy"
        ):
            ids.append(company.pk)

        elif (
            canonical_key == "macrokiosk"
            and company_key in {
                "macrokiosk",
                "macrokioskcompany"
            }
        ):
            ids.append(company.pk)

        elif (
            canonical_key == "tecforte"
            and company_key in {
                "tecforte",
                "tecfortesdnbhd"
            }
        ):
            ids.append(company.pk)

        elif canonical_key == "raddish" and "raddish" in company_key:
            ids.append(company.pk)

        elif canonical_key == "nevigate" and "nevigate" in company_key:
            ids.append(company.pk)

    return ids

def hr_company_name(user):
    profile = UserProfile.objects.filter(user=user).first()
    if profile and profile.company_name.strip():
        return profile.company_name.strip()
    application_type = user_application_type(user)
    if application_type == "insitemy":
        return "InsiteMy"
    if application_type == "tecforte":
        return "TecForte Sdn Bhd"
    if application_type == "raddish":
        return profile.company_name.strip() if profile and profile.company_name.strip() else "Raddish Technology"
    if application_type == "nevigate":
        return profile.company_name.strip() if profile and profile.company_name.strip() else "Nevigate Global Network"
    return "Macro Kiosk"



# Company HR team management. Each primary HR login owns a shared team of up to three accounts.
HR_TEAM_OWNER_KEY = "hr_team_owner_id"
MACRO_KIOSK_HR_OWNER_KEY = "macro_kiosk_hr_owner_id"  # Backward compatibility for existing linked MacroKiosk users.


def _hr_team_owner_for_user(user):
    """Resolve the primary HR login for the current company's shared HR team."""
    if not user or not user.is_authenticated or get_role(user) != "hr":
        return None
    profile = UserProfile.objects.filter(user=user).first()
    data = profile.profile_data if profile and isinstance(profile.profile_data, dict) else {}
    owner_id = data.get(HR_TEAM_OWNER_KEY) or data.get(MACRO_KIOSK_HR_OWNER_KEY)
    if owner_id:
        owner = User.objects.filter(pk=owner_id, is_active=True).first()
        if owner:
            return owner
    return user


def _hr_team_users(owner):
    if not owner:
        return []
    owner_profile = UserProfile.objects.filter(user=owner).first()
    users = [owner]
    if owner_profile:
        for profile in UserProfile.objects.select_related("user").filter(
            application_type=owner_profile.application_type
        ):
            data = profile.profile_data if isinstance(profile.profile_data, dict) else {}
            linked_owner = data.get(HR_TEAM_OWNER_KEY) or data.get(MACRO_KIOSK_HR_OWNER_KEY)
            if str(linked_owner or "") == str(owner.pk) and profile.user.is_active:
                users.append(profile.user)
    unique = {item.pk: item for item in users}
    return sorted(unique.values(), key=lambda item: (item.date_joined, item.pk))


def _is_macro_kiosk_hr(user):
    return bool(user and user.is_authenticated and get_role(user) == "hr" and user_application_type(user) == "macro_kiosk")


def _macro_kiosk_primary_user():
    candidates = []
    for candidate in _users_for_role("hr"):
        profile = UserProfile.objects.filter(user=candidate).first()
        if profile and (
            application_type_for_company_name(profile.company_name) == "macro_kiosk"
            or profile.application_type == "macro_kiosk"
        ):
            candidates.append(candidate)
    return min(candidates, key=lambda item: (item.date_joined, item.pk)) if candidates else None


def _macro_kiosk_team_users(owner):
    return _hr_team_users(owner) if owner else []


def _macro_kiosk_owner_for_user(user):
    return _hr_team_owner_for_user(user) if _is_macro_kiosk_hr(user) else None

def role_landing_url(user):
    return reverse("dashboard")


def application_form_slug(app):
    return _prefill_form_type(app) if app.company else ""


def is_insitemy_application(app):
    return application_form_slug(app) == "insitemy"


def is_macro_kiosk_application(app):
    return application_form_slug(app) == "macro_kiosk"

def is_tecforte_application(app):
    return application_form_slug(app) == "tecforte"

def is_raddish_application(app):
    return application_form_slug(app) == "raddish"

def is_nevigate_application(app):
    return application_form_slug(app) == "nevigate"

def is_supported_application_company(company):
    if not company or not company.name:
        return False
    key = re.sub(r"[^a-z0-9]", "", company.name.casefold())
    return any(fragment in key for fragment in (
        "insitemy", "macrokiosk", "macro", "tecforte", "raddish", "nevigate"
    ))



def role_required(*allowed_roles):
    def decorator(view):
        @wraps(view)
        @login_required(login_url="/login/")
        def wrapped(request, *args, **kwargs):
            if get_role(request.user) not in allowed_roles:
                messages.error(request, "You are not authorized to access this page.")
                return redirect("dashboard")
            return view(request, *args, **kwargs)
        return wrapped
    return decorator



def _attach_logout_confirmation(response, script_id="candidate-logout-confirmation"):
    """Make sidebar logout links show a confirmation modal on candidate pages."""
    logout_url = json.dumps(reverse("logout"))
    handler = f"""<script id="{script_id}">
    (function () {{
      if (window.__candidateLogoutConfirmationAttached) return;
      window.__candidateLogoutConfirmationAttached = true;

      var logoutUrl = {logout_url};
      var backdrop = null;

      function closeLogoutConfirm(modalEl) {{
        if (!modalEl) return;
        // Close directly instead of relying on Bootstrap's data-dismiss handler;
        // this also works when the page has a different/missing Bootstrap bundle.
        modalEl.classList.remove("show");
        modalEl.style.display = "none";
        modalEl.setAttribute("aria-hidden", "true");
        modalEl.removeAttribute("aria-modal");
        document.body.classList.remove("modal-open");
        document.body.style.removeProperty("padding-right");
        document.querySelectorAll(".modal-backdrop").forEach(function (item) {{ item.remove(); }});
        if (backdrop) {{
          backdrop.remove();
          backdrop = null;
        }}
      }}

      function openLogoutConfirm() {{
        var modalEl = document.getElementById("logoutModal");
        if (!modalEl) {{
          var wrapper = document.createElement("div");
          wrapper.innerHTML =
            '<div class="custom-modal"><div class="modal fade" id="logoutModal" tabindex="-1" aria-hidden="true">' +
            '<div class="modal-dialog modal-dialog-centered"><div class="modal-content">' +
            '<div class="modal-header"><h1 class="modal-title fs-5">Confirm</h1>' +
            '<button type="button" class="btn-close" data-logout-dismiss="true" aria-label="Close"></button></div>' +
            '<div class="modal-body"><div class="py-3"><p class="text-small font-weight-400">Are you sure you want to log out?</p></div></div>' +
            '<div class="modal-footer"><button type="button" class="brand-button me-1" data-logout-dismiss="true">Stay Connected</button>' +
            '<a class="brand-button-alt" href="' + logoutUrl + '">Logout</a></div>' +
            '</div></div></div></div>';
          document.body.appendChild(wrapper.firstElementChild);
          modalEl = document.getElementById("logoutModal");
        }}

        if (window.bootstrap && window.bootstrap.Modal) {{
          window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
          return;
        }}

        // Fallback for pages where Bootstrap's JavaScript bundle is unavailable.
        modalEl.style.display = "block";
        modalEl.classList.add("show");
        modalEl.setAttribute("aria-hidden", "false");
        modalEl.setAttribute("role", "dialog");
        modalEl.setAttribute("aria-modal", "true");
        document.body.classList.add("modal-open");

        if (!backdrop) {{
          backdrop = document.createElement("div");
          backdrop.className = "modal-backdrop fade show";
          backdrop.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:1040;";
          backdrop.addEventListener("click", function () {{ closeLogoutConfirm(modalEl); }});
          document.body.appendChild(backdrop);
        }}
        modalEl.style.position = "fixed";
        modalEl.style.inset = "0";
        modalEl.style.zIndex = "1055";
        modalEl.style.overflowY = "auto";
      }}

      document.addEventListener("click", function (event) {{
        var dismiss = event.target.closest("#logoutModal .btn-close, #logoutModal [data-logout-dismiss], #logoutModal [data-bs-dismiss='modal']");
        if (dismiss) {{
          event.preventDefault();
          event.stopPropagation();
          event.stopImmediatePropagation();
          closeLogoutConfirm(document.getElementById("logoutModal"));
          return;
        }}

        var control = event.target.closest("a, button, [role='button']");
        if (!control || control.closest("#logoutModal")) return;

        var label = (control.textContent || "").trim();
        var href = control.getAttribute("href") || "";
        var targetPath = "";
        try {{ targetPath = new URL(href, window.location.origin).pathname; }} catch (_) {{}}
        var logoutPath = new URL(logoutUrl, window.location.origin).pathname;

        if (!(/^(logout|sign out)$/i.test(label) || (targetPath && targetPath === logoutPath))) return;

        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        openLogoutConfirm();
      }}, true);
    }})();
    </script>"""

    response.content = response.content.replace(
        b"</body>", handler.encode("utf-8") + b"</body>"
    )
    return response

def safe_next_url(request, value):
    value = (value or "").strip()
    if not value:
        return ""
    allowed_hosts = {request.get_host()}
    return value if url_has_allowed_host_and_scheme(value, allowed_hosts=allowed_hosts, require_https=request.is_secure()) else ""


def candidate_for_user(user):
    if not user or not user.is_authenticated:
        return None
    candidate = getattr(user, "candidate_profile", None)
    if candidate:
        return candidate
    if user.email:
        return Candidate.objects.filter(email__iexact=user.email).first()
    return None


def _invitation_candidate(email, user=None):
    email = email.strip().lower()
    if user is None:
        accounts = list(User.objects.select_for_update().filter(email__iexact=email).order_by("pk")[:2])
        if len(accounts) > 1:
            raise ValidationError("Multiple accounts use this email. Please resolve the duplicate accounts before inviting this candidate.")
        user = accounts[0] if accounts else None
    if user:
        if get_role(user) != "candidate" or user.email.strip().lower() != email:
            raise ValidationError("This email belongs to a different account type.")
        candidate = Candidate.objects.filter(user=user).first()
        if candidate:
            if candidate.email.strip().lower() != email:
                raise ValidationError("The candidate profile email does not match the account email. Please correct the profile first.")
            return candidate
    candidate = Candidate.objects.select_for_update().filter(email__iexact=email, user__isnull=True).order_by("pk").first()
    if not candidate:
        return Candidate.objects.create(email=email, user=user)
    if user:
        candidate.user = user
        candidate.save(update_fields=["user"])
    return candidate


def candidate_queryset_for_user(user):
    role = get_role(user)
    if role in {"administration", "hr"}:
        return Candidate.objects.all()
    if role == "agent":
        ids = AgentClient.objects.filter(agent=user).values_list("candidate_id", flat=True)
        return Candidate.objects.filter(pk__in=ids)
    candidate = candidate_for_user(user)
    return Candidate.objects.filter(pk=candidate.pk) if candidate else Candidate.objects.none()


def dashboard_metrics(user):
    role = get_role(user)
    if role == "candidate":
        candidate = candidate_for_user(user)
        if not candidate:
            return {"role": "candidate", "account_type": "Free", "valid_till": None, "remaining_days": 0, "application_submitted": 0}
        subscription = Subscription.objects.filter(candidate=candidate).first()
        return {
            "role": "candidate",
            "account_type": subscription.account_type if subscription else "Free",
            "valid_till": subscription.valid_till.isoformat() if subscription and subscription.valid_till else None,
            "remaining_days": subscription.remaining_days if subscription else 0,
            "application_submitted": JobApplication.objects.filter(candidate=candidate, status="submitted").count(),
        }
    if role == "agent":
        ids = AgentClient.objects.filter(agent=user).values_list("candidate_id", flat=True)
        return {
            "role": "agent",
            "client_count": Candidate.objects.filter(pk__in=ids).count(),
            "submitted_count": JobApplication.objects.filter(candidate_id__in=ids, status="submitted").count(),
        }
    if role == "hr":
        company_name = hr_company_name(user)
        company = Company.objects.filter(name__iexact=company_name).first()
        received_qs = JobApplication.objects.filter(status="submitted", company=company) if company else JobApplication.objects.none()
        invite_qs = Invitation.objects.filter(sent_at__isnull=False, application__company=company) if company else Invitation.objects.none()
        return {
            "role": "hr",
            "received_count": received_qs.count(),
            "invite_count": invite_qs.count(),
        }
    return {
        "role": "administration",
        "total_candidates": Candidate.objects.count(),
        "paid_subscriptions": Subscription.objects.filter(paid=True).count(),
        "received_count": JobApplication.objects.filter(status="submitted").count(),
        "feedback_count": Feedback.objects.count(),
    }


def check_email_availability(request):
    email = (request.GET.get("email") or "").strip().lower()
    if not email:
        return JsonResponse({"available": None, "message": "Enter your email address."})
    exists = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists()
    return JsonResponse({"available": not exists, "message": "This email is already registered. Please log in." if exists else "Email is available."})


@ensure_csrf_cookie
def login_view(request):
    if request.user.is_authenticated:
        next_url = safe_next_url(request, request.GET.get("next") or request.POST.get("next"))
        return redirect(next_url or role_landing_url(request.user))
    next_url = safe_next_url(request, request.GET.get("next"))
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        password = request.POST.get("password", "")
        next_url = safe_next_url(request, request.POST.get("next"))
        inactive_user = User.objects.filter(email__iexact=email, is_active=False).first()
        if inactive_user:
            onboarding = HROnboardingForm.objects.filter(hr_user=inactive_user).first()
            if onboarding and onboarding.status != "ready":
                messages.error(request, "Your company onboarding is still being processed. You will receive an email when your HR login is ready.")
                return render(request, "core/login.html", {"next": next_url})
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        authenticated = None
        if user:
            authenticated = authenticate(request, username=user.get_username(), password=password)
            if authenticated is None and user.check_password(password):
                authenticated = user
        if authenticated:
            auth_login(request, authenticated)
            request.session.set_expiry(1209600 if request.POST.get("remember") == "true" else 0)
            return redirect(next_url or role_landing_url(authenticated))
        messages.error(request, "Invalid email or password.")
    return render(request, "core/login.html", {"next": next_url})

@role_required("candidate")
def refer_friend(request):
    """Send a simple registration/referral email from a candidate account."""
    if request.method != "POST":
        return redirect("submitted_applications")
    email = (request.POST.get("email") or "").strip().lower()
    from django.core.validators import validate_email
    try:
        validate_email(email)
        subject = "A friend invited you to check Stalwart Business Solutions"
        register_url = request.build_absolute_uri(reverse("signup"))
        body = (
            "Hello,\n\nA friend has referred you to Stalwart Business Solutions. "
            "Please check the platform and register if you are interested.\n\n"
            f"Register here: {register_url}\n\nStalwart Business Solutions"
        )
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)
        EmailLog.objects.create(recipient=email, subject=subject, success=True)
        messages.success(request, f"Referral invitation sent to {email}.")
    except ValidationError:
        messages.error(request, "Please enter a valid email address.")
    except Exception as exc:
        EmailLog.objects.create(recipient=email or "unknown@example.com", subject="Friend referral invitation", success=False, error=str(exc))
        messages.error(request, "Referral email could not be sent. Please check the email settings.")
    return redirect("submitted_applications")


def reset_password(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()

        if not email:
            messages.error(request, "Please enter your email address.")
            return render(request, "core/reset-password.html")

        user = User.objects.filter(
            email__iexact=email,
            is_active=True,
        ).first()

        # Always show the same message so we don't reveal
        # whether an email address exists in the system.
        if user:
            token = default_token_generator.make_token(user)

            request.session["password_reset_user_id"] = user.pk
            request.session["password_reset_token"] = token
            request.session["password_reset_email"] = user.email

            reset_url = request.build_absolute_uri(
                reverse(
                    "password_reset_confirm",
                    kwargs={"uid": user.pk, "token": token},
                )
            )

            email_html = render_to_string(
                "core/email-reset-password.html",
                {
                    "reset_url": reset_url,
                    "email": user.email,
                },
                request=request,
            )

            send_mail(
                subject="Reset your Stalwart Business Solutions password",
                message=(
                    "A password reset was requested for your Stalwart Business "
                    "Solutions account.\n\n"
                    f"Reset your password here: {reset_url}"
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                html_message=email_html,
                fail_silently=False,
            )

        messages.success(
            request,
            "If an account exists with that email address, "
            "password reset instructions have been sent.",
        )
        return render(request, "core/reset-password.html")

    return render(request, "core/reset-password.html")


def password_reset_confirm(request, uid, token):
    if request.user.is_authenticated:
        return redirect("dashboard")

    try:
        user = User.objects.get(
            pk=uid,
            is_active=True,
        )
    except User.DoesNotExist:
        messages.error(request, "This password reset link is invalid or expired.")
        return redirect("reset_password")

    if not default_token_generator.check_token(user, token):
        messages.error(request, "This password reset link is invalid or expired.")
        return redirect("reset_password")

    if request.method == "POST":
        otp = request.POST.get("otp", "").strip()
        password = request.POST.get("pass", "")
        confirm = request.POST.get("cpass", "")

        # OTP is optional for the first implementation because
        # the secure Django token is already validating the link.
        # If the form sends an OTP, validate it against the session.
        stored_otp = request.session.get("password_reset_otp")

        if stored_otp and otp != stored_otp:
            messages.error(request, "The OTP entered is incorrect.")
            return render(
                request,
                "core/password-set-page.html",
                {"email": user.email},
            )

        if len(password) < 8:
            messages.error(
                request,
                "Password must be at least 8 characters long.",
            )
        elif password != confirm:
            messages.error(
                request,
                "Passwords do not match.",
            )
        else:
            user.set_password(password)
            user.save(update_fields=["password"])

            request.session.pop("password_reset_user_id", None)
            request.session.pop("password_reset_token", None)
            request.session.pop("password_reset_email", None)
            request.session.pop("password_reset_otp", None)

            messages.success(
                request,
                "Your password has been updated successfully. "
                "You can now log in.",
            )
            return redirect("login")

    return render(
        request,
        "core/password-set-page.html",
        {"email": user.email},
    )


@login_required(login_url="/login/")
@login_required(login_url="/login/")
def logout_view(request):
    # The existing UI uses a normal link, while newer forms may use POST.
    # Support both so logout always works from every page.
    auth_logout(request)
    if request.method == "POST":
        messages.success(request, "You have been logged out successfully.")
    return redirect("login")


def signup(request):
    if request.user.is_authenticated:
        return redirect(role_landing_url(request.user))

    next_url = safe_next_url(request, request.GET.get("next"))
    invitation = None
    account_invitation = None
    invitation_token = request.GET.get("invitation", "").strip()
    account_invite_token = request.GET.get("account_invite", "").strip()

    # Recover an invitation from a candidate application URL.
    if next_url and "/candidate/application/" in next_url:
        token = next_url.rstrip("/").split("/")[-1]
        try:
            invitation = Invitation.objects.select_related(
                "application__candidate",
                "application__company",
            ).get(token=token, active=True)
            invitation_token = str(invitation.token)
        except (Invitation.DoesNotExist, ValueError):
            invitation = None

    if invitation is None and invitation_token:
        invitation = (
            Invitation.objects.select_related(
                "application__candidate",
                "application__company",
            )
            .filter(token=invitation_token, active=True)
            .first()
        )

    if account_invite_token:
        account_invitation = (
            AccountInvitation.objects.select_related("company")
            .filter(token=account_invite_token, active=True)
            .first()
        )

    if request.method == "POST":
        full_name = request.POST.get("address", "").strip()
        email = request.POST.get("email", "").strip().lower()
        password = request.POST.get("pass", "")
        confirm = request.POST.get("cpass", "")
        next_url = safe_next_url(request, request.POST.get("next"))
        selected_role = request.POST.get("userRole", "jobSeeker").strip()
        employment_upload = request.FILES.get("employment_form")
        extra_uploads = request.FILES.getlist("additional_documents")
        allowed_onboarding_extensions = {".pdf", ".doc", ".docx"}
        upload_error = ""
        for upload in ([employment_upload] if employment_upload else []) + extra_uploads:
            if Path(upload.name).suffix.lower() not in allowed_onboarding_extensions:
                upload_error = "Employment forms and supporting documents must be PDF, DOC or DOCX files."
                break
            if upload.size > 15 * 1024 * 1024:
                upload_error = "Each onboarding file must be 15 MB or smaller."
                break
        if upload_error:
            messages.error(request, upload_error)

        if upload_error:
            pass
        elif account_invitation:
            invited_email = account_invitation.email.strip().lower()
            if email != invited_email:
                messages.error(request, "Please use the email address that received this invitation.")
            elif User.objects.filter(email__iexact=email).exists():
                messages.error(request, "You are an existing user. Please login instead.")
            elif account_invitation.target_role == "hr" and not employment_upload:
                messages.error(request, "Please upload your company's employment form before completing HR registration.")
            elif not full_name or not email or not password:
                messages.error(request, "Please fill in all required fields.")
            elif len(password) < 8:
                messages.error(request, "Password must be at least 8 characters long.")
            elif password != confirm:
                messages.error(request, "Password and Confirm Password don't match.")
            elif request.POST.get("accept") != "true":
                messages.error(request, "Please accept the terms and conditions.")
            else:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=email, email=email, password=password, first_name=full_name,
                        is_active=(account_invitation.target_role != "hr")
                    )
                    group, _ = Group.objects.get_or_create(name=account_invitation.target_role)
                    user.groups.add(group)
                    profile, _ = UserProfile.objects.get_or_create(user=user)
                    if account_invitation.target_role == "hr" and account_invitation.company:
                        profile.company_name = account_invitation.company.name
                        profile.application_type = (
                            application_type_for_company_name(account_invitation.company.name)
                            or "macro_kiosk"
                        )
                        profile.save(update_fields=["company_name", "application_type", "updated_at"])
                    if account_invitation.target_role == "candidate":
                        candidate = _invitation_candidate(email, user=user)
                        candidate.full_name = full_name
                        candidate.save(update_fields=["full_name"])
                        Subscription.objects.get_or_create(candidate=candidate)
                    elif account_invitation.target_role == "hr" and account_invitation.company:
                        from datetime import timedelta
                        onboarding = HROnboardingForm.objects.create(hr_user=user, company_name=account_invitation.company.name, employment_form=employment_upload, implementation_due_at=timezone.now() + timedelta(hours=36), status="pending")
                        for extra_file in extra_uploads:
                            HROnboardingDocument.objects.create(onboarding=onboarding, file=extra_file, original_name=extra_file.name)
                        account_invitation.company.is_active = False
                        account_invitation.company.save(update_fields=["is_active", "updated_at"])
                        admin_users = User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(groups__name__in=ROLE_GROUPS["administration"])).distinct()
                        admin_emails = list(admin_users.exclude(email="").values_list("email", flat=True))
                        admin_emails += [item[1] for item in getattr(settings, "ADMINS", []) if len(item) > 1 and item[1]]
                        if getattr(settings, "EDOCS_ADMIN_EMAIL", ""):
                            admin_emails.append(settings.EDOCS_ADMIN_EMAIL)
                        admin_emails = list(dict.fromkeys(admin_emails))
                        action_token = signing.dumps({"onboarding_id": onboarding.pk}, salt="hr-onboarding-email-action")
                        activate_url = request.build_absolute_uri(reverse("admin_onboarding_email_action", args=[action_token, "ready"]))
                        changes_url = request.build_absolute_uri(reverse("admin_onboarding_email_action", args=[action_token, "needs_changes"]))
                        for admin_user in admin_users:
                            Notification.objects.create(recipient=admin_user, title=f"HR form uploaded: {onboarding.company_name}", message=f"{onboarding.company_name} uploaded its employment form. Use the email links to confirm when the form is connected.", target_url=reverse("dashboard"))
                        if admin_emails:
                            try:
                                from django.core.mail import EmailMessage
                                mail = EmailMessage(subject=f"eDocs HR form uploaded: {onboarding.company_name}", body=f"Company: {onboarding.company_name}\nHR: {full_name} ({email})\n\nThe employment form and supporting documents are attached. After the backend form is connected and tested, open this link to select the connected form and activate HR login: {activate_url}\n\nIf the submitted form needs changes, use: {changes_url}\n\nThe HR login activation email is sent immediately after confirmation (normally within a few minutes). This is email-based communication; no admin onboarding page is needed.", from_email=settings.DEFAULT_FROM_EMAIL, to=admin_emails)
                                for upload in [onboarding.employment_form, *[d.file for d in onboarding.documents.all()]]:
                                    try: upload.open("rb"); mail.attach(Path(upload.name).name, upload.read()); upload.close()
                                    except Exception: pass
                                mail.send(fail_silently=False)
                                for recipient in admin_emails: EmailLog.objects.create(recipient=recipient, subject=mail.subject, success=True)
                            except Exception as exc:
                                for recipient in admin_emails: EmailLog.objects.create(recipient=recipient, subject=f"eDocs HR form uploaded: {onboarding.company_name}", success=False, error=str(exc))
                    account_invitation.used_at = timezone.now()
                    account_invitation.active = False
                    account_invitation.save(update_fields=["used_at", "active"])
                if account_invitation.target_role == "hr":
                    messages.success(request, "Company registered successfully. Your employment form has been sent to eDocs admin. HR login will be enabled after the form is implemented.")
                    return redirect("login")
                auth_login(request, user)
                return redirect(next_url or role_landing_url(user))

        elif invitation:
            # An invited candidate can only create a candidate account with
            # the email address to which the invitation was sent.
            invited_email = invitation.application.candidate.email.strip().lower()
            if email != invited_email:
                messages.error(request, "Please use the email address that received this invitation.")
            elif User.objects.filter(email__iexact=email).exists():
                messages.error(request, "You are an existing user. Please login instead.")
            elif not full_name or not email or not password:
                messages.error(request, "Please fill in all required fields.")
            elif len(password) < 8:
                messages.error(request, "Password must be at least 8 characters long.")
            elif password != confirm:
                messages.error(request, "Password and Confirm Password don't match.")
            elif request.POST.get("accept") != "true":
                messages.error(request, "Please accept the terms and conditions.")
            else:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=email,
                        email=email,
                        password=password,
                        first_name=full_name,
                    )
                    candidate = invitation.application.candidate
                    candidate.user = user
                    candidate.full_name = full_name
                    candidate.email = email
                    candidate.save()
                    Subscription.objects.get_or_create(candidate=candidate)
                    group, _ = Group.objects.get_or_create(name="candidate")
                    user.groups.add(group)
                auth_login(request, user)
                return redirect("candidate_application", token=invitation.token)

        else:
            role_map = {
                "jobSeeker": "candidate",
                "employer": "hr",
                "agency": "agent",
            }
            role = role_map.get(selected_role)
            application_type = request.POST.get("application_type", "").strip().lower()
            company_name = request.POST.get("company_name", "").strip()

            if not role:
                messages.error(request, "Please choose a valid account role.")
            elif role == "hr" and not company_name:
                messages.error(request, "Please enter your company name.")
            elif role == "hr" and not employment_upload:
                messages.error(request, "Please upload your employment application form to complete company onboarding.")
            elif not full_name or not email or not password:
                messages.error(request, "Please fill in all required fields.")
            elif len(password) < 8:
                messages.error(request, "Password must be at least 8 characters long.")
            elif password != confirm:
                messages.error(request, "Password and Confirm Password don't match.")
            elif User.objects.filter(email__iexact=email).exists():
                messages.error(request, "You are an existing user. Please login instead.")
            elif User.objects.filter(username__iexact=email).exists():
                messages.error(request, "An account already exists for this email. Please login instead.")
            elif request.POST.get("accept") != "true":
                messages.error(request, "Please accept the terms and conditions.")
            else:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=email,
                        email=email,
                        password=password,
                        first_name=full_name,
                        is_active=(role != "hr"),
                    )
                    group, _ = Group.objects.get_or_create(name=role)
                    user.groups.add(group)

                    profile, _ = UserProfile.objects.get_or_create(user=user)
                    if role == "hr":
                        profile.company_name = company_name
                        profile.application_type = application_type if application_type in {"macro_kiosk", "insitemy", "tecforte"} else "macro_kiosk"
                        profile.save(update_fields=["company_name", "application_type", "updated_at"])
                        company, _ = Company.objects.get_or_create(name=company_name, defaults={"email": email, "phone": "", "is_active": False})
                        company.is_active = False
                        company.save(update_fields=["is_active", "updated_at"])
                        from datetime import timedelta
                        onboarding = HROnboardingForm.objects.create(
                            hr_user=user, company_name=company_name, employment_form=employment_upload,
                            implementation_due_at=timezone.now() + timedelta(hours=36), status="pending"
                        )
                        for extra_file in extra_uploads:
                            HROnboardingDocument.objects.create(onboarding=onboarding, file=extra_file, original_name=extra_file.name)
                        admin_users = User.objects.filter(is_active=True).filter(Q(is_superuser=True) | Q(groups__name__in=ROLE_GROUPS["administration"])).distinct()
                        action_token = signing.dumps({"onboarding_id": onboarding.pk}, salt="hr-onboarding-email-action")
                        activate_url = request.build_absolute_uri(reverse("admin_onboarding_email_action", args=[action_token, "ready"]))
                        changes_url = request.build_absolute_uri(reverse("admin_onboarding_email_action", args=[action_token, "needs_changes"]))
                        for admin_user in admin_users:
                            Notification.objects.create(recipient=admin_user, title=f"HR form uploaded: {company_name}", message=f"{company_name} uploaded its employment form. Use the email links to confirm when the form is connected.", target_url=reverse("dashboard"))
                        try:
                            from django.core.mail import EmailMessage
                            admin_emails = list(admin_users.exclude(email="").values_list("email", flat=True))
                            admin_emails += [item[1] for item in getattr(settings, "ADMINS", []) if len(item) > 1 and item[1]]
                            if getattr(settings, "EDOCS_ADMIN_EMAIL", ""):
                                admin_emails.append(settings.EDOCS_ADMIN_EMAIL)
                            admin_emails = list(dict.fromkeys(admin_emails))
                            if admin_emails:
                                mail = EmailMessage(subject=f"eDocs HR form uploaded: {company_name}", body=f"Company: {company_name}\nHR: {full_name} ({email})\n\nThe employment form and supporting documents are attached. After the backend form is connected and tested, open this link to select the connected form and activate HR login: {activate_url}\n\nIf the submitted form needs changes, use: {changes_url}\n\nThe HR login activation email is sent immediately after confirmation (normally within a few minutes). This is email-based communication; no admin onboarding page is needed.", from_email=settings.DEFAULT_FROM_EMAIL, to=admin_emails)
                                uploads = [onboarding.employment_form] + [d.file for d in onboarding.documents.all()]
                                for upload in uploads:
                                    try:
                                        upload.open("rb"); mail.attach(Path(upload.name).name, upload.read()); upload.close()
                                    except Exception:
                                        pass
                                mail.send(fail_silently=False)
                                for recipient in admin_emails: EmailLog.objects.create(recipient=recipient, subject=mail.subject, success=True)
                        except Exception as exc:
                            for recipient in admin_emails: EmailLog.objects.create(recipient=recipient, subject=f"eDocs HR form uploaded: {company_name}", success=False, error=str(exc))

                    if role == "candidate":
                        candidate = _invitation_candidate(email, user=user)
                        candidate.full_name = full_name
                        candidate.save(update_fields=["full_name"])
                        Subscription.objects.get_or_create(candidate=candidate)

                if role == "hr":
                    messages.success(request, "Company registered successfully. Your uploaded form has been sent to eDocs admin. You will receive an email when your HR login is ready.")
                    return redirect("login")
                auth_login(request, user)
                return redirect(next_url or role_landing_url(user))

    return render(
        request,
        "core/signup.html",
        {
            "next": next_url,
            "invitation": invitation,
            "invitation_token": invitation_token,
            "account_invitation": account_invitation,
            "account_invite_token": account_invite_token,
            "form_data": request.POST if request.method == "POST" else {},
        },
    )

def admin_onboarding_email_action(request, token, action):
    """Confirm an onboarding decision from the admin email; no admin onboarding page is required."""
    if action not in {"ready", "needs_changes"}:
        raise Http404("Invalid onboarding action.")
    try:
        payload = signing.loads(token, salt="hr-onboarding-email-action", max_age=60 * 60 * 24 * 30)
        onboarding = HROnboardingForm.objects.select_related("hr_user").get(pk=payload["onboarding_id"])
    except (signing.BadSignature, signing.SignatureExpired, KeyError, HROnboardingForm.DoesNotExist, TypeError):
        return render(request, "core/email-onboarding-action.html", {"error": "This email link is invalid or expired."}, status=400)

    if request.method == "POST":
        if action == "ready":
            slug = (request.POST.get("connected_form_slug") or "").strip().lower()
            if slug not in {"raddish", "nevigate", "macro_kiosk", "insitemy", "tecforte"}:
                messages.error(request, "Choose the connected form before activating HR access.")
            else:
                onboarding.status = "ready"
                onboarding.connected_form_slug = slug
                onboarding.ready_at = timezone.now()
                onboarding.save(update_fields=["status", "connected_form_slug", "ready_at"])
                onboarding.hr_user.is_active = True
                onboarding.hr_user.save(update_fields=["is_active"])
                company, _ = Company.objects.get_or_create(name=onboarding.company_name, defaults={"email": onboarding.hr_user.email, "phone": ""})
                company.is_active = True
                company.save(update_fields=["is_active", "updated_at"])
                Notification.objects.create(recipient=onboarding.hr_user, title="Your HR account is ready", message=f"{onboarding.company_name}'s employment form is connected. You can now log in to eDocs.", target_url=reverse("login"))
                email_sent = False
                try:
                    send_mail(f"{onboarding.company_name} HR account is ready", f"Hello {onboarding.hr_user.first_name},\n\nYour company's employment form has been connected and your HR login is now active. You can log in here: {request.build_absolute_uri(reverse('login'))}\n\nYour Agent must still request and receive your approval before inviting candidates with this form.\n\neDocs", settings.DEFAULT_FROM_EMAIL, [onboarding.hr_user.email], fail_silently=False)
                    EmailLog.objects.create(recipient=onboarding.hr_user.email, subject=f"{onboarding.company_name} HR account is ready", success=True)
                    email_sent = True
                except Exception as exc:
                    EmailLog.objects.create(recipient=onboarding.hr_user.email, subject=f"{onboarding.company_name} HR account is ready", success=False, error=str(exc))
                status_message = (f"{onboarding.company_name} is ready. HR login is active and the HR email has been sent.") if email_sent else (f"{onboarding.company_name} is ready and HR login is active, but the email could not be sent. Check EmailLog and SMTP settings.")
                return render(request, "core/email-onboarding-action.html", {"success": status_message})
        else:
            onboarding.status = "rejected"
            onboarding.save(update_fields=["status"])
            try:
                send_mail(f"Action needed for {onboarding.company_name} onboarding", f"Hello {onboarding.hr_user.first_name},\n\nWe need an update to the employment form you submitted for {onboarding.company_name}. Please reply to the eDocs admin email for details.\n\neDocs", settings.DEFAULT_FROM_EMAIL, [onboarding.hr_user.email], fail_silently=False)
            except Exception:
                pass
            return render(request, "core/email-onboarding-action.html", {"success": "The request was marked as needing changes. The HR contact has been notified."})
    return render(request, "core/email-onboarding-action.html", {"onboarding": onboarding, "action": action})


def agent_hr_email_decision(request, token, action):
    """Allow the HR contact to approve/decline agent access from their email."""
    if action not in {"approve", "deny"}:
        raise Http404("Invalid access decision.")
    try:
        payload = signing.loads(token, salt="agent-hr-access-email", max_age=60 * 60 * 24 * 7)
        link = AgentHRClient.objects.select_related("agent", "hr_user").get(agent_id=payload["agent_id"], hr_user_id=payload["hr_id"])
    except (signing.BadSignature, signing.SignatureExpired, KeyError, AgentHRClient.DoesNotExist, TypeError):
        return render(request, "core/email-onboarding-action.html", {"error": "This access request link is invalid or expired."}, status=400)
    if request.method == "POST":
        requested_status = "approved" if action == "approve" else "denied"
        if link.status in {"approved", "denied"}:
            existing_decision = "approved" if link.status == "approved" else "declined"
            return render(
                request,
                "core/email-onboarding-action.html",
                {"success": f"This request has already been {existing_decision}."},
            )
        link.status = requested_status
        link.save(update_fields=["status", "updated_at"])
        profile = UserProfile.objects.filter(user=link.hr_user).first()
        company_name = (profile.company_name if profile else "") or link.hr_user.email
        decision = "approved" if action == "approve" else "declined"
        Notification.objects.create(recipient=link.agent, title=f"Company access {decision}", message=f"{company_name} {decision} your request to add them as a client.", target_url=reverse("dashboard"))
        try:
            send_mail(f"{company_name} {decision} your eDocs access request", f"Hello {link.agent.first_name or link.agent.email},\n\n{company_name} has {decision} your request. " + ("The company is now available in your Send Invite company dropdown." if action == "approve" else "You cannot send invitations for this company unless HR approves a new request.") + "\n\neDocs", settings.DEFAULT_FROM_EMAIL, [link.agent.email], fail_silently=False)
        except Exception:
            pass
        return render(request, "core/email-onboarding-action.html", {"success": f"You have {decision} the agent's company access request."})
    return render(request, "core/email-onboarding-action.html", {"access_link": link, "action": action})


@role_required("hr")
def manage_agent_client_request(request, pk, action):
    if request.method != "POST" or action not in {"approve", "deny"}: return redirect("dashboard")
    link = get_object_or_404(AgentHRClient, pk=pk, hr_user=request.user)
    link.status = "approved" if action == "approve" else "denied"
    link.save(update_fields=["status", "updated_at"])
    profile = UserProfile.objects.filter(user=request.user).first()
    company_name = (profile.company_name if profile else "") or request.user.email
    Notification.objects.create(recipient=link.agent, title=f"Company access {link.status}", message=f"{company_name} {link.status} your Add Client request.", target_url=reverse("dashboard"))
    try:
        send_mail(f"{company_name} {link.status} your eDocs access request", f"Hello {link.agent.first_name or link.agent.email},\n\n{company_name} {link.status} your request to add them as a client.\n\neDocs", settings.DEFAULT_FROM_EMAIL, [link.agent.email], fail_silently=True)
    except Exception:
        pass
    messages.success(request, f"Agent access {link.status}.")
    return redirect("dashboard")


@login_required(login_url="/login/")
def dashboard(request):
    role = get_role(request.user)
    metrics = dashboard_metrics(request.user)
    app_type = user_application_type(request.user) if role == "hr" else ""
    context = {
        "role": role,
        **metrics,
        "hr_application_type": app_type,
        "hr_company_name": (
            getattr(getattr(request.user, "profile", None), "company_name", "")
            or (
                "InsiteMy" if app_type == "insitemy"
                else "Tecforte Sdn Bhd" if app_type == "tecforte"
                else "Raddish Technology" if app_type == "raddish"
                else "Nevigate Global Network" if app_type == "nevigate"
                else "Macro Kiosk" if app_type == "macro_kiosk"
                else ""
            )
        ),
        "hr_onboarding_form": HROnboardingForm.objects.filter(hr_user=request.user).first() if role == "hr" else None,
        "pending_agent_requests": AgentHRClient.objects.filter(hr_user=request.user, status="pending").select_related("agent") if role == "hr" else [],
        "admin_onboarding_count": HROnboardingForm.objects.exclude(status="ready").count() if role == "administration" else 0,
        "notifications": Notification.objects.filter(
            recipient=request.user, is_read=False
        ).order_by("-created_at")[:8],
    }
    return render(request, "core/index.html", context)


@login_required(login_url="/login/")
def open_notification(request, pk):
    notification = get_object_or_404(
        Notification,
        pk=pk,
        recipient=request.user,
    )
    notification.is_read = True
    notification.save(update_fields=["is_read"])
    return redirect(notification.target_url or "dashboard")


@login_required(login_url="/login/")
def mark_notifications_read(request):
    if request.method == "POST":
        Notification.objects.filter(
            recipient=request.user, is_read=False
        ).update(is_read=True)
    return redirect(request.POST.get("next") or "dashboard")


@login_required(login_url="/login/")
def dashboard_data(request):
    return JsonResponse(dashboard_metrics(request.user), safe=True)


@role_required("hr", "administration")
def company_page(request, company_name):
    company_name = company_name.strip().lower()
    if company_name not in {"insitemy", "macro kiosk", "tecforte", "tecforte sdn bhd"}:
        raise Http404("Application workflow not found.")

    if get_role(request.user) == "hr":
        expected = user_application_type(request.user)
        if (company_name == "insitemy" and expected != "insitemy") or (
            company_name == "macro kiosk" and expected != "macro_kiosk"
        ):
            return redirect("insitemy" if expected == "insitemy" else "macro_kiosk")

    display_name = (
        "InsiteMy" if company_name == "insitemy"
        else "Tecforte Sdn Bhd" if company_name in {"tecforte", "tecforte sdn bhd"}
        else "Macro Kiosk"
    )
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    return render(
        request,
        "core/hr-invite.html",
        {
            "hr_entry": True,
            "company": display_name,
            "application_type": ("tecforte" if company_name in {"tecforte", "tecforte sdn bhd"} else company_name.replace(" ", "_")),
            "hr_profile": profile,
        },
    )


@role_required("hr", "administration")
def insitemy(request):
    return company_page(request, "InsiteMy")


@role_required("hr", "administration")
def macro_kiosk(request):
    return company_page(request, "Macro Kiosk")





def _audit_event(request, app, action):
    """Record a business-workflow event for the application audit timeline."""
    if not app:
        return
    ip_address = request.META.get("REMOTE_ADDR") or None
    AuditTrail.objects.create(
        application=app,
        user=request.user if getattr(request, "user", None) and request.user.is_authenticated else None,
        action=action,
        ip_address=ip_address,
        location=_ip_location(ip_address) if ip_address else "",
    )


def _send_account_invitation_email(request, invitation):
    """Send an account invitation for HR/Agent/Candidate onboarding."""
    email = invitation.email
    target = invitation.get_target_role_display()
    company_name = invitation.company.name if invitation.company else ""
    signup_url = request.build_absolute_uri(
        reverse("signup") + "?account_invite=" + str(invitation.token)
    )
    login_url = request.build_absolute_uri(reverse("login"))
    if invitation.target_role == "candidate" and invitation.company:
        subject = f"{company_name} - Application Invitation"
        purpose = (
            f"You have been invited to use Stalwart Business Solutions to apply "
            f"for {company_name}. Please register or log in to continue with the application."
        )
    elif invitation.target_role == "hr":
        subject = "Stalwart Business Solutions - HR Account Invitation"
        purpose = (
            "You have been invited to register as an HR user. "
            "This account will be connected to the assigned company so you can access its applications."
        )
    else:
        subject = "Stalwart Business Solutions - Account Invitation"
        purpose = (
            f"You have been invited to register as a {target.lower()} on Stalwart Business Solutions."
        )

    body = (
        f"Dear {email},\n\n{purpose}\n\n"
        f"If you already have an account, please log in here:\n{login_url}\n\n"
        f"If you do not have an account, register here:\n{signup_url}\n\n"
        "Stalwart Business Solutions"
    )
    try:
        send_mail(
            subject, body, settings.DEFAULT_FROM_EMAIL, [email],
            fail_silently=False,
        )
        invitation.sent_at = timezone.now()
        invitation.save(update_fields=["sent_at"])
        EmailLog.objects.create(recipient=email, subject=subject, success=True)
        return True
    except Exception as exc:
        EmailLog.objects.create(recipient=email, subject=subject, success=False, error=str(exc))
        return False



def _send_invitation_email(request, invitation):
    app = invitation.application
    candidate = app.candidate

    link = request.build_absolute_uri(
        reverse(
            "candidate_invitation",
            kwargs={"token": invitation.token},
        )
    )

    sender_name = (
        request.user.get_full_name()
        or request.user.email
        or "HR Team"
    )

    subject = f"{app.company.name} - Job Application Invitation"

    body = (
        f"Dear {candidate.full_name or 'Candidate'},\n\n"
        f"{sender_name} from {app.company.name} has invited you "
        "to complete your job application.\n\n"
        "Secure application link:\n"
        f"{link}\n\n"
        "Please do not share this link with anyone.\n\n"
        "Stalwart Business Solutions"
    )

    try:
        send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [candidate.email],
            fail_silently=False,
        )

        EmailLog.objects.create(
            recipient=candidate.email,
            subject=subject,
            success=True,
        )

        invitation.sent_at = timezone.now()
        invitation.save(update_fields=["sent_at"])

        app.status = "invited"
        app.save(update_fields=["status", "updated_at"])

        return True

    except Exception as exc:
        EmailLog.objects.create(
            recipient=candidate.email,
            subject=subject,
            success=False,
            error=str(exc),
        )

        return False




@role_required("hr", "administration", "agent", "candidate")
def send_invite_page(request):
    role = get_role(request.user)
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    # HR invitations are company-scoped by the HR account.  The company can
    # also be supplied by the Job Application > Send an Invite link.
    company_key = (request.GET.get("company") or "").strip().lower()
    if role == "hr":
        company_name = hr_company_name(request.user)
        inferred_type = application_type_for_company_name(company_name)
        company_key = inferred_type or "macro_kiosk"
    else:
        selected_company = Company.objects.filter(name__iexact=company_key, is_active=True).first() if company_key else None
        company_name = selected_company.name if selected_company else (
            "InsiteMy" if company_key == "insitemy"
            else "Macro Kiosk" if company_key in {"macro_kiosk", "macro kiosk"}
            else ""
        )
        if selected_company:
            company_key = selected_company.name
    company_options = []
    if role == "administration":
        company_options = [(company.name, company.name) for company in Company.objects.filter(is_active=True, archived=False).order_by("name")]
    elif role == "agent":
        approved = AgentHRClient.objects.filter(agent=request.user, status="approved", hr_user__is_active=True).select_related("hr_user", "hr_user__profile", "hr_user__onboarding_form")
        for link in approved:
            try:
                onboarding = link.hr_user.onboarding_form
            except HROnboardingForm.DoesNotExist:
                onboarding = None
            profile_name = (link.hr_user.profile.company_name if hasattr(link.hr_user, "profile") else "")
            # HR approval controls whether the company is selectable. Show the
            # approved HR company's registered name immediately; form setup can
            # be completed independently.
            display_name = (
                onboarding.company_name
                if onboarding and onboarding.company_name
                else profile_name
            ) or hr_company_name(link.hr_user)
            if is_supported_application_company(
                Company(name=display_name, email="", phone="")
            ):
                company_options.append((display_name, display_name))

    response = render(request, "core/send-invite.html", {
        "role": role,
        "profile": profile,
        "company_name": company_name,
        "company_key": company_key,
        "company_options": company_options,
    })
    # MacroKiosk HR only: make any plain logout link open the existing
    # confirmation modal. The modal's own Logout link performs the logout
    # only after the HR user confirms. Other company pages remain unchanged.
        # MacroKiosk HR only: confirm before logging out from Send Invite page.
    if role == "hr" and inferred_type == "macro_kiosk":
        logout_url = json.dumps(reverse("logout"))
        handler = f"""<script id="macro-hr-send-invite-logout">
        (function() {{
          var logoutUrl = {logout_url};
          function openLogoutConfirm() {{
            var modalEl = document.getElementById("logoutModal");
            if (!modalEl) {{
              var wrapper = document.createElement("div");
              wrapper.innerHTML = '<div class="custom-modal"><div class="modal fade" id="logoutModal" tabindex="-1" aria-hidden="true"><div class="modal-dialog modal-dialog-centered"><div class="modal-content"><div class="modal-header"><h1 class="modal-title fs-5">Confirm</h1><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button></div><div class="modal-body"><div class="py-3"><p class="text-small font-weight-400">Are you sure you want to log out?</p></div></div><div class="modal-footer"><button type="button" class="brand-button me-1" data-bs-dismiss="modal">Stay Connected</button><a class="brand-button-alt" href="' + logoutUrl + '">Logout</a></div></div></div></div></div>';
              document.body.appendChild(wrapper.firstElementChild);
              modalEl = document.getElementById("logoutModal");
            }}
            if (window.bootstrap && window.bootstrap.Modal) {{
              window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
            }} else {{
              window.location.assign(logoutUrl);
            }}
          }}
          document.addEventListener("click", function(event) {{
            var control = event.target.closest("a, button, [role='button']");
            if (!control || control.closest("#logoutModal")) return;
            var label = (control.textContent || "").trim();
            var href = control.getAttribute("href") || "";
            var path = "";
            try {{ path = new URL(href, window.location.origin).pathname; }} catch (_) {{}}
            var logoutPath = new URL(logoutUrl, window.location.origin).pathname;
            if (!(/^(logout|sign out)$/i.test(label) || (path && path === logoutPath))) return;
            event.preventDefault();
            event.stopPropagation();
            event.stopImmediatePropagation();
            openLogoutConfirm();
          }}, true);
        }})();
        </script>"""
        response.content = response.content.replace(
            b"</body>", handler.encode("utf-8") + b"</body>"
        )

    return response

@role_required("hr", "administration", "agent", "candidate")
def send_invitation(request):
    """Unified invitation sender for HR, agents and candidates."""
    if request.method != "POST":
        return redirect(role_landing_url(request.user))

    sender_role = get_role(request.user)
    recipient_role = request.POST.get("recipient_role", "candidate").strip().lower()
    raw_company = request.POST.get("company", "").strip().lower()
    raw_emails = request.POST.get("emails", "") or request.POST.get("email", "")
    emails = list(dict.fromkeys(
        email.strip().lower()
        for email in re.split(r"[,;\s]+", raw_emails)
        if email.strip()
    ))
    name = request.POST.get("name", "").strip()
    phone = request.POST.get("phone", "").strip()

    allowed_targets = {
        "hr": {"candidate", "agent"},
        "agent": {"candidate", "hr"},
        "candidate": {"hr", "agent"},
        "administration": {"candidate", "agent", "hr"},
    }
    if recipient_role not in allowed_targets.get(sender_role, set()):
        messages.error(request, "That invitation type is not available for your account.")
        return redirect(role_landing_url(request.user))
    if not emails:
        messages.error(request, "Please enter at least one email address.")
        return redirect(role_landing_url(request.user))

    from django.core.validators import validate_email
    for email in emails:
        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, f"Invalid email address: {email}")
            return redirect(role_landing_url(request.user))

    # An agent inviting a new HR client supplies the company's name.
    if sender_role == "agent" and recipient_role == "hr":
        client_company_name = (request.POST.get("client_company_name") or name).strip()
        if not client_company_name:
            messages.error(request, "Please enter the company name.")
            return redirect(role_landing_url(request.user))
        company, _ = Company.objects.get_or_create(name=client_company_name, defaults={"email": emails[0], "phone": ""})
    # HR accounts are permanently scoped to their registered company.
    elif sender_role == "hr":
        onboarding = HROnboardingForm.objects.filter(hr_user=request.user, status="ready").exclude(connected_form_slug="").first()
        if onboarding:
            company, _ = Company.objects.get_or_create(name=onboarding.company_name, defaults={"email": request.user.email, "phone": ""})
        else:
            application_type = user_application_type(request.user)
            company_name = hr_company_name(request.user)
            company = Company.objects.filter(
                name__iexact=company_name,
                is_active=True,
            ).first()
            if company is None and application_type in {"insitemy", "macro_kiosk", "tecforte", "raddish", "nevigate"}:
                company, _ = Company.objects.get_or_create(
                    name=company_name,
                    defaults={"email": request.user.email, "phone": ""},
                )
    elif sender_role == "administration" and recipient_role == "candidate":
        requested_company = (request.POST.get("company") or "").strip()
        company = Company.objects.filter(name__iexact=requested_company, is_active=True).first()
        if company is None:
            form_type = application_type_for_company_name(requested_company)
            canonical_names = {
                "insitemy": "InsiteMy",
                "macro_kiosk": "Macro Kiosk",
                "tecforte": "TecForte Sdn Bhd",
                "raddish": "Raddish Technology",
                "nevigate": "Nevigate Global Network",
            }
            if form_type in canonical_names:
                company, _ = Company.objects.get_or_create(
                    name=canonical_names[form_type],
                    defaults={"email": "", "phone": ""},
                )
                company.is_active = True
                if company.archived:
                    company.archived = False
                    company.archived_at = None
                company.save(update_fields=["is_active", "archived", "archived_at", "updated_at"])
            else:
                messages.error(request, "Please select an active company from Job Application.")
                return redirect("send_invite_page")
    elif sender_role == "agent" and recipient_role == "candidate":
        approved_links = AgentHRClient.objects.filter(
            agent=request.user,
            status="approved",
            hr_user__is_active=True,
        ).select_related("hr_user", "hr_user__profile", "hr_user__onboarding_form")
        requested_name = (request.POST.get("company_name") or request.POST.get("company") or "").strip()
        chosen = None
        if requested_name:
            for link in approved_links:
                onboarding = getattr(link.hr_user, "onboarding_form", None)
                profile = getattr(link.hr_user, "profile", None)
                display_name = (
                    getattr(onboarding, "company_name", "")
                    or getattr(profile, "company_name", "")
                    or hr_company_name(link.hr_user)
                )
                if requested_name.casefold() in {display_name.strip().casefold(), link.hr_user.email.strip().casefold()}:
                    chosen = link
                    break
        if chosen is None and not requested_name:
            chosen = approved_links.first()
        if chosen:
            try:
                connected_name = chosen.hr_user.onboarding_form.company_name
            except HROnboardingForm.DoesNotExist:
                connected_name = ""
            connected_name = connected_name or (
                getattr(getattr(chosen.hr_user, "profile", None), "company_name", "")
                or hr_company_name(chosen.hr_user)
            )
            company, _ = Company.objects.get_or_create(
                name=connected_name,
                defaults={"email": chosen.hr_user.email, "phone": ""},
            )
        else:
            messages.error(request, "Please select a company approved by HR.")
            return redirect("send_invite_page")
    else:
        sender_type = user_application_type(request.user)
        company_name = hr_company_name(request.user) if sender_role == "hr" else ""
        company = (
            Company.objects.filter(name__iexact=company_name, is_active=True).first()
            if company_name
            else None
        )
        if company is None and sender_type in {"insitemy", "macro_kiosk", "tecforte", "raddish", "nevigate"}:
            fallback_name = {
                "insitemy": "InsiteMy",
                "macro_kiosk": "Macro Kiosk",
                "tecforte": "TecForte Sdn Bhd",
                "raddish": "Raddish Technology",
                "nevigate": "Nevigate Global Network",
            }[sender_type]
            company, _ = Company.objects.get_or_create(
                name=fallback_name,
                defaults={"email": request.user.email, "phone": ""},
            )

    if recipient_role in {"candidate", "hr"} and company is None:
        messages.error(request, "The application company could not be resolved for this account.")
        return redirect(role_landing_url(request.user))
    if recipient_role == "candidate" and not is_supported_application_company(company):
        messages.error(request, "Only configured application forms are available for invitation.")
        return redirect(role_landing_url(request.user))


    if recipient_role == "candidate":
        if company is None:
            messages.error(request, "Please select the company application to send.")
            return redirect(role_landing_url(request.user))

        sent = failed = 0
        for email in emails:
            try:
                with transaction.atomic():
                    candidate = _invitation_candidate(email)
                    changed = False
                    if name and not candidate.full_name:
                        candidate.full_name = name; changed = True
                    if phone and not candidate.phone:
                        candidate.phone = phone; changed = True
                    if changed:
                        candidate.save(update_fields=["full_name", "phone"])

                    Subscription.objects.get_or_create(candidate=candidate)

                    if sender_role == "agent":
                        AgentClient.objects.get_or_create(
                            agent=request.user,
                            candidate=candidate,
                        )

                    Invitation.objects.filter(
                        application__candidate=candidate,
                        application__company=company,
                        active=True,
                    ).update(active=False)
                    application = JobApplication.objects.create(
                        candidate=candidate, company=company, status="draft", data={}
                    )
                    invitation = Invitation.objects.create(
                        application=application, invited_by=request.user
                    )

                # Existing users receive the same secure application link, with
                # a clear login/register instruction in the email.
                link = request.build_absolute_uri(
                    reverse("candidate_invitation", kwargs={"token": invitation.token})
                )
                login_url = request.build_absolute_uri(reverse("login"))
                signup_url = request.build_absolute_uri(
                    reverse("signup") + "?invitation=" + str(invitation.token)
                )
                subject = f"{company.name} - Job Application Invitation"
                body = (
                    f"Dear {candidate.full_name or 'Candidate'},\n\n"
                    f"{request.user.get_full_name() or request.user.email} has invited you "
                    f"to apply for {company.name} using Stalwart Business Solutions.\n\n"
                    "If you already have an account, log in first and then open the application:\n"
                    f"{login_url}\n{link}\n\n"
                    "If you do not have an account, register here:\n"
                    f"{signup_url}\n\nStalwart Business Solutions"
                )
                try:
                    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)
                    invitation.sent_at = timezone.now()
                    invitation.save(update_fields=["sent_at"])
                    application.status = "invited"
                    application.save(update_fields=["status", "updated_at"])
                    EmailLog.objects.create(recipient=email, subject=subject, success=True)
                    _audit_event(request, application, "invite_sent")
                    sent += 1
                except Exception as exc:
                    EmailLog.objects.create(recipient=email, subject=subject, success=False, error=str(exc))
                    failed += 1
            except Exception as exc:
                failed += 1
                if isinstance(exc, ValidationError):
                    messages.error(request, " ".join(exc.messages))
                EmailLog.objects.create(
                    recipient=email, subject=f"{company.name} - Job Application Invitation",
                    success=False, error=str(exc)
                )
        if sent:
            messages.success(request, f"{sent} invitation(s) sent successfully.")
        if failed:
            messages.error(request, f"{failed} invitation(s) failed. Open EmailLog for the exact error.")
        if sender_role == "hr" and user_application_type(request.user) == "macro_kiosk" and sent:
            from django.utils.html import escape
            return HttpResponse(
                "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
                "<title>Invitation sent</title><link href='/static/core/assets/css/master.css' rel='stylesheet'><link href='/static/core/assets/css/style.css' rel='stylesheet'>"
                "</head><body><div class='modal fade show' style='display:block;background:rgba(0,0,0,.45)' role='dialog' aria-modal='true'>"
                "<div class='modal-dialog modal-dialog-centered'><div class='modal-content'><div class='modal-header'><h5 class='modal-title'>Success</h5></div>"
                f"<div class='modal-body'><p>Invitation sent successfully. ({escape(str(sent))} sent)</p></div>"
                f"<div class='modal-footer'><a class='brand-button-alt' href='{escape(reverse('send_invite_page'))}'>OK</a></div>"
                "</div></div></div></body></html>"
            )
        return redirect(role_landing_url(request.user))

    # HR/Agent account invitation.
    sent = failed = 0
    for email in emails:
        existing = AccountInvitation.objects.filter(
            email__iexact=email, target_role=recipient_role, active=True
        ).first()
        if existing:
            existing.active = False
            existing.save(update_fields=["active"])
        invitation = AccountInvitation.objects.create(
            email=email, invited_by=request.user,
            target_role=recipient_role, company=company
        )
        if _send_account_invitation_email(request, invitation):
            sent += 1
        else:
            failed += 1
    if sent:
        messages.success(request, f"{sent} account invitation(s) sent successfully.")
    if failed:
        messages.error(request, f"{failed} invitation(s) failed. Check EmailLog for the SMTP error.")
    return redirect(role_landing_url(request.user))


@role_required("agent")
def search_agent_clients(request):
    """Search registered HR/company accounts for an agent's Add Client flow."""
    query = request.GET.get("q", "").strip()
    if len(query) < 1:
        return JsonResponse({"results": []})
    hr_group = Group.objects.filter(name__iexact="hr").first()
    users = User.objects.filter(Q(profile__company_name__icontains=query) | Q(first_name__icontains=query) | Q(email__icontains=query))
    if hr_group:
        users = users.filter(groups=hr_group)
    users = users.select_related("profile", "onboarding_form").distinct().order_by("profile__company_name", "id")[:15]
    results = []
    for user in users:
        try:
            profile = user.profile
        except UserProfile.DoesNotExist:
            profile = None
        results.append({
            "id": user.id,
            "name": (profile.company_name if profile else "") or user.get_full_name() or user.email,
            "email": user.email,
        })
    return JsonResponse({"results": results})


@role_required("agent")
def add_agent_client(request):
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "POST request required."}, status=405)
    client_id = request.POST.get("client_id", "").strip() or request.POST.get("candidate_id", "").strip()
    if not client_id.isdigit():
        return JsonResponse({"success": False, "message": "Please select a registered HR client."}, status=400)
    client = get_object_or_404(User, pk=int(client_id))
    if get_role(client) != "hr":
        return JsonResponse({"success": False, "message": "This account is not an HR client."}, status=400)
    # Create an access request only. HR must explicitly approve it before
    # the company is available in the agent's Send Invite dropdown.
    profile = UserProfile.objects.filter(user=client).first()
    onboarding = HROnboardingForm.objects.filter(hr_user=client).first()
    link, created = AgentHRClient.objects.get_or_create(
        agent=request.user,
        hr_user=client,
        defaults={"status": "pending"},
    )
    if not created and link.status == "denied":
        link.status = "pending"
        link.save(update_fields=["status", "updated_at"])
        created = True
    if created:
        company_label = (
            onboarding.company_name if onboarding
            else (profile.company_name if profile else "")
        ) or client.email
        Notification.objects.create(recipient=client, title="Agent requests company access", message=f"{request.user.get_full_name() or request.user.email} requested permission to add {company_label} as a client.", target_url=reverse("dashboard"))
        try:
            decision_token = signing.dumps({"agent_id": request.user.pk, "hr_id": client.pk}, salt="agent-hr-access-email")
            approve_url = request.build_absolute_uri(reverse("agent_hr_email_decision", args=[decision_token, "approve"]))
            deny_url = request.build_absolute_uri(reverse("agent_hr_email_decision", args=[decision_token, "deny"]))
            agent_name = request.user.get_full_name() or request.user.email
            subject = f"Company access request from {agent_name}"
            body = (f"Hello {client.first_name or client.email},\n\n{agent_name} ({request.user.email}) requests access to {company_label} so they can send job application invitations for your company.\n\nApprove: {approve_url}\n\nDecline: {deny_url}\n\nThese links expire after 7 days. If you did not expect this request, decline it.\n\neDocs")
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [client.email], fail_silently=False)
            EmailLog.objects.create(recipient=client.email, subject=subject, success=True)
        except Exception as exc:
            EmailLog.objects.create(recipient=client.email or "unknown@example.com", subject="Company access request", success=False, error=str(exc))
            return JsonResponse({"success": False, "message": "Access request was recorded, but the email could not be sent. Check SMTP settings."}, status=500)
    return JsonResponse({"success": True, "message": "Access request email sent to HR for approval." if created else ("Client access is already approved." if link.status == "approved" else "Your access request is already pending.")})


@role_required("agent")
def invite_agent_client(request):
    """Send a purpose-specific eDocs invitation to a new client HR contact."""
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "POST request required."}, status=405)
    company_name = (request.POST.get("company_name") or "").strip()
    email = (request.POST.get("email") or "").strip().lower()
    from django.core.validators import validate_email
    if not company_name:
        return JsonResponse({"success": False, "message": "Enter the company name."}, status=400)
    try:
        validate_email(email)
    except ValidationError:
        return JsonResponse({"success": False, "message": "Enter a valid HR email address."}, status=400)

    existing_user = User.objects.filter(email__iexact=email).first()
    if existing_user:
        if get_role(existing_user) != "hr":
            return JsonResponse({"success": False, "message": "This email is already registered under another account type."}, status=409)
        link, created = AgentHRClient.objects.get_or_create(agent=request.user, hr_user=existing_user, defaults={"status": "pending"})
        if not created and link.status == "denied":
            link.status = "pending"
            link.save(update_fields=["status", "updated_at"])
            created = True
        if created:
            profile = UserProfile.objects.filter(user=existing_user).first()
            company_label = (profile.company_name if profile else "") or existing_user.email
            Notification.objects.create(recipient=existing_user, title="Agent requests company access", message=f"{request.user.get_full_name() or request.user.email} requested permission to add {company_label} as a client.", target_url=reverse("dashboard"))
            try:
                decision_token = signing.dumps({"agent_id": request.user.pk, "hr_id": existing_user.pk}, salt="agent-hr-access-email")
                approve_url = request.build_absolute_uri(reverse("agent_hr_email_decision", args=[decision_token, "approve"]))
                deny_url = request.build_absolute_uri(reverse("agent_hr_email_decision", args=[decision_token, "deny"]))
                agent_name = request.user.get_full_name() or request.user.email
                subject = f"Company access request from {agent_name}"
                body = f"Hello {existing_user.first_name or existing_user.email},\n\n{agent_name} ({request.user.email}) requests access to {company_label} so they can send job application invitations for your company.\n\nApprove: {approve_url}\n\nDecline: {deny_url}\n\nThese links expire after 7 days.\n\neDocs"
                send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [existing_user.email], fail_silently=False)
                EmailLog.objects.create(recipient=existing_user.email, subject=subject, success=True)
            except Exception as exc:
                EmailLog.objects.create(recipient=existing_user.email, subject="Company access request", success=False, error=str(exc))
                return JsonResponse({"success": False, "message": "Access request was recorded, but the email could not be sent. Check SMTP settings."}, status=500)
            return JsonResponse({"success": True, "message": f"Access request email sent to the existing HR account {existing_user.email}."})
        return JsonResponse({"success": True, "message": "Access is already approved." if link.status == "approved" else "An access request is already pending."})

    company, _ = Company.objects.get_or_create(
        name=company_name,
        defaults={"email": email, "phone": ""},
    )
    invitation = AccountInvitation.objects.create(
        email=email, invited_by=request.user, target_role="hr", company=company, active=True
    )
    invite_link = request.build_absolute_uri(reverse("signup") + "?account_invite=" + str(invitation.token))
    profile = UserProfile.objects.filter(user=request.user).first()
    agency = (profile.company_name if profile else "") or request.user.get_full_name() or request.user.username
    subject = f"{agency} has invited you to join eDocs"
    body = (
        f"Hello {company_name},\n\n"
        f"{agency} has invited you to join eDocs, a secure way to share and manage candidateâ€™s documents.\n\n"
        f"Join here: {invite_link}\n\n"
        "If you already have an account, please log in to continue.\n\neDocs"
    )
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)
        invitation.sent_at = timezone.now()
        invitation.save(update_fields=["sent_at"])
        EmailLog.objects.create(recipient=email, subject=subject, success=True)
    except Exception as exc:
        EmailLog.objects.create(recipient=email, subject=subject, success=False, error=str(exc))
        invitation.active = False
        invitation.save(update_fields=["active"])
        return JsonResponse({"success": False, "message": "The invitation email could not be sent. Check your email/SMTP settings and try again."}, status=500)
    return JsonResponse({"success": True, "message": f"Invitation sent to {email}."})


@login_required(login_url="/login/")
@role_required("hr")
def upload_hr_employment_form(request):
    if request.method != "POST":
        return redirect("dashboard")
    uploaded = request.FILES.get("employment_form")
    if not uploaded:
        messages.error(request, "Please choose an employment form to upload.")
        return redirect("dashboard")
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    company_name = (profile.company_name or request.POST.get("company_name", "")).strip()
    if not company_name:
        messages.error(request, "Please add your company name to your profile first.")
        return redirect("dashboard")
    from datetime import timedelta
    form, created = HROnboardingForm.objects.get_or_create(hr_user=request.user, defaults={"company_name": company_name, "employment_form": uploaded, "implementation_due_at": timezone.now() + timedelta(hours=36)})
    if not created:
        form.company_name = company_name
        form.employment_form = uploaded
        form.uploaded_at = timezone.now()
        form.implementation_due_at = timezone.now() + timedelta(hours=36)
        form.save()
    # Notify the agent who invited this HR account, when applicable.
    inviter = AccountInvitation.objects.filter(email__iexact=request.user.email, target_role="hr", invited_by__isnull=False).order_by("-id").first()
    if inviter and inviter.invited_by and inviter.invited_by.email:
        subject = f"{company_name} uploaded its employment form"
        body = (f"Hello,\n\n{company_name} has uploaded its employment form and completed the initial onboarding step successfully. A copy of the form is attached.\nThe form is expected to be implemented within 36 hours.\n\nStalwart Business Solutions")
        try:
            form.employment_form.open("rb")
            try:
                attachment_data = form.employment_form.read()
            finally:
                form.employment_form.close()
            filename = Path(form.employment_form.name).name
            content_type = getattr(uploaded, "content_type", "application/octet-stream")
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [inviter.invited_by.email], fail_silently=False, attachments=[(filename, attachment_data, content_type)])
            EmailLog.objects.create(recipient=inviter.invited_by.email, subject=subject, success=True)
        except Exception as exc:
            EmailLog.objects.create(recipient=inviter.invited_by.email, subject=subject, success=False, error=str(exc))
    messages.success(request, "Employment form uploaded. The agent who invited you has been notified.")
    return redirect("dashboard")


def candidate_invitation(request, token):
    invitation = get_object_or_404(Invitation.objects.select_related("application__candidate"), token=token, active=True)
    app = invitation.application
    if request.user.is_authenticated:
        role = get_role(request.user)
        if role != "candidate":
            messages.error(request, "This invitation is for a candidate account.")
            return redirect("dashboard")
        candidate = candidate_for_user(request.user)
        if not candidate or candidate.pk != app.candidate_id:
            messages.error(request, "Please use the candidate account associated with this invitation.")
            return redirect("dashboard")
        return redirect("candidate_application", token=invitation.token)
    next_url = reverse("candidate_application", kwargs={"token": invitation.token})
    return render(request, "core/candidate_invitation.html", {"invitation": invitation, "application": app, "company": app.company, "next": next_url})


def _section_from_request(request):
    section = (request.POST.get("save_section") or request.POST.get("section") or "").strip().lower()
    aliases = {
        "personal": "personal_information", "personal_info": "personal_information", "address": "personal_information",
        "iq": "iq_test", "documents_submission": "documents", "employment": "employment_expectations",
        "expectations": "employment_expectations", "references": "reference", "declaration_form": "declaration",
    }
    return aliases.get(section, section)


def _collect_post_data(request):
    data = {}
    for key, values in request.POST.lists():
        if key in IGNORED_POST_FIELDS:
            continue
        key = key.strip()
        if not key:
            continue
        # ``name`` appears in a few consent/signature blocks in the legacy
        # Macro Kiosk HTML. They all used the same POST name, so Django receives
        # a list such as ["Buvana", "Buvana", "Buvana"]. The candidate's
        # identity is the first non-empty value; do not store the duplicate
        # consent-field values as the candidate name.
        if key == "name":
            first_value = next((v for v in values if str(v).strip()), "")
            data[key] = normalize_person_name(first_value)
        else:
            data[key] = values[0] if len(values) == 1 else values
    return data


def _macro_section_post_values(request, section, values):


    
    # MacroKiosk only: the Driving Licence answer is now one radio field.
    # Keep the legacy keys too so existing PDF/HR display mappings continue working.
    if section == "macro_section_4":
        # MacroKiosk General Information: persist exactly one answer per question.
        for yes_number in (3, 5, 7, 9, 11, 13, 15, 17):
            no_number = yes_number + 1
            detail_number = (yes_number - 3) // 2 + 2
            yes_selected = bool(request.POST.get(f"macro_4_checkbox_{yes_number}"))
            no_selected = bool(request.POST.get(f"macro_4_checkbox_{no_number}"))
            choice = "Yes" if yes_selected else "No" if no_selected else ""
            values[f"macro_4_checkbox_{yes_number}"] = "Yes" if choice == "Yes" else ""
            values[f"macro_4_checkbox_{no_number}"] = "No" if choice == "No" else ""
            if choice == "No":
                values[f"elaborate_{detail_number}"] = ""
            elif choice == "Yes":
                values[f"elaborate_{detail_number}"] = str(request.POST.get(f"elaborate_{detail_number}", "") or "").strip()

        physical_choice = str(request.POST.get("macro_physical_impairment", "") or "").strip()
        if physical_choice in {"Yes", "No"}:
            values["macro_physical_impairment"] = physical_choice
            values["macro_4_checkbox_1"] = "Yes" if physical_choice == "Yes" else ""
            values["macro_4_checkbox_2"] = "No" if physical_choice == "No" else ""
            if physical_choice != "Yes":
                values["elaborate"] = ""
        driving_choice = str(request.POST.get("macro_driving_licence", "") or "").strip()
        if driving_choice not in {"Yes", "No"}:
            # Backward compatibility with older deployed HTML revisions.
            driving_yes = bool(request.POST.get("macro_4_checkbox_19"))
            driving_no = bool(request.POST.get("macro_4_checkbox_20"))
            driving_class = str(request.POST.get("elaborate_10", "") or "").strip()
            if driving_yes and not driving_no:
                driving_choice = "Yes"
            elif driving_no and not driving_yes:
                driving_choice = "No"
            elif driving_yes and driving_no:
                driving_choice = "Yes" if driving_class else "No"

        values["macro_driving_licence"] = driving_choice
        values["macro_4_checkbox_19"] = "Yes" if driving_choice == "Yes" else ""
        values["macro_4_checkbox_20"] = "No" if driving_choice == "No" else ""

    if section == "macro_section_3":
        for field_name in ("lang_other", "lang_other_2"):
            value = request.POST.get(field_name, "").strip()
            values[field_name] = value

    if section == "macro_section_1":
        # Canonical family field names are used in the current candidate form.
        # Accept legacy variants too, so old form revisions cannot drop values.
        for relation in ("father", "mother", "spouse", "children", "brothers", "sisters"):
            for suffix, aliases in {
                "age": (f"{relation}_age",),
                "occupation": (f"{relation}_occupation", f"{relation}_job"),
                "place_of_work": (
                    f"{relation}_place_of_work", f"{relation}_work",
                    f"{relation}_place", f"{relation}_workplace",
                    f"{relation}_work_place", f"{relation}_placeofwork",
                ),
            }.items():
                canonical = f"{relation}_{suffix}"
                current = values.get(canonical)
                if current not in (None, "", [], {}):
                    continue
                for alias in aliases:
                    candidate = request.POST.get(alias, "")
                    if str(candidate or "").strip():
                        values[canonical] = candidate
                        break

    return values

def _section_field_names(section, request):
    keys = set(request.POST.keys()) - IGNORED_POST_FIELDS
    if section == "personal_information":
        exact = {
            "position_applied", "others", "name", "passportnumber", "nationality", "dob", "age",
            "gender","race","marital_status", "marital", "height", "weight", "bmi", "email", "phone",
            "medical_condition", "medical_condition_details", "criminal_offence", "criminal_offence_details",
            "same_as_residential",
        }
        prefixes = ("residential_", "permanent_")
    elif section == "iq_test":
        exact, prefixes = set(), ("iq_",)
    elif section == "consent":
        exact, prefixes = {"consentname", "appname", "nric", "date"}, ("consent_attachment_",)
    elif section == "documents":
        exact, prefixes = set(), (
            "personality_test_result", "updated_resume", "identity_document",
            "academic_certificate", "payslips",
        )
    elif section == "employment_expectations":
        exact = {
            "willing_to_travel", "willing_to_relocates", "own_transport",
            "lastsalary", "lastsalary_2", "expectedsalary", "notice_period", "stalwart_referral",
        }
        prefixes = ()
    elif section == "reference":
        exact = {
            "ref1name", "ref1pos", "ref1com", "ref1email", "ref1phn",
            "ref2name", "ref2pos", "ref2com", "ref2email", "ref2phn",
        }
        prefixes = ()
    elif section == "declaration":
        exact = {"declaration_appname", "appplace", "dateapplied"}
        prefixes = ("applicant_signature",)
    elif section.startswith("macro_section_"):
        macro_fields = {
            "macro_section_1": {
                "position_applied",
                "macro_1_checkbox_1","macro_1_checkbox_2","macro_1_checkbox_3","macro_1_checkbox_4",
                "macro_1_checkbox_5","macro_1_checkbox_6","macro_1_checkbox_7","macro_1_checkbox_8",
                "macro_1_checkbox_9","macro_1_checkbox_10","macro_1_checkbox_11","macro_1_checkbox_12",
                "others","others_2","residence_other","macro_doc_1_1","name","address","address_2","dob","age","gender",
                "dob_2","email","passportnumber","marital","nationality","nationality_2","nationality_3",
                "nationality_4","father","mother","spouse","children","brothers","sisters",
                # Family Information
                "father_age","father_occupation","father_place_of_work",
                "mother_age","mother_occupation","mother_place_of_work",
                "spouse_age","spouse_occupation","spouse_place_of_work",
                "children_age","children_occupation","children_place_of_work",
                "brothers_age","brothers_occupation","brothers_place_of_work",
                "sisters_age","sisters_occupation","sisters_place_of_work",
            },
            "macro_section_2": {
                "datefrom","dateto","height","location","superior","position","ssalary","esalary",
                "reasons","macro_2_text_1"
            },
            "macro_section_3": {
                
                "macro_edu_college",  
                "macro_edu_location",

    
                "height","location","yearfrom","yearto","qualification","height_2","location_2",
                "yearfrom_2","yearto_2","qualification_2","height_3","height_4","height_5",
                "lang","lang_2","lang_3","lang_4","lang_5","lang_6","lang_7","lang_8","lang_9",
                "lang_10","lang_11","lang_12","lang_13","lang_14","lang_15","lang_16","lang_17","lang_18",
                "others","others_2"
            },
            "macro_section_4": {
                "macro_4_checkbox_1","macro_4_checkbox_2","macro_4_checkbox_3","macro_4_checkbox_4",
                "macro_4_checkbox_5","macro_4_checkbox_6","macro_4_checkbox_7","macro_4_checkbox_8",
                "macro_4_checkbox_9","macro_4_checkbox_10","macro_4_checkbox_11","macro_4_checkbox_12",
                "macro_4_checkbox_13","macro_4_checkbox_14","macro_4_checkbox_15","macro_4_checkbox_16",
                "macro_4_checkbox_17","macro_4_checkbox_18","macro_4_checkbox_19","macro_4_checkbox_20","macro_driving_licence","macro_physical_impairment",
                "elaborate","elaborate_2","elaborate_3","elaborate_4","elaborate_5","elaborate_6",
                "elaborate_7","elaborate_8","elaborate_9","elaborate_10","lastsalary","lastsalary_2",
                "expectedsalary","ref1name","ref1pos","ref1com","ref1email","ref1phn",
                "ref1name_2","ref1pos_2","ref1com_2","ref1email_2","ref1phn_2","appname","dateapplied","macro_declaration_signature"
            },
            "macro_section_5": {"macro_5_yourname","macro_5_nric","macro_5_name","macro_5_date","macro_doc_5_1","macro_background_signature","name","date","nric","macro_5_consent"},
            "macro_section_6": {"macro_6_text_1"},
            "macro_section_7": {"macro_7_name","macro_7_nric","macro_7_date","name","nric","date","macro_7_consent",
                "office_full_name","office_permanent_address","office_current_address","office_dob","office_age","office_sex",
                "office_place_of_birth","office_email","office_identity_card","office_marital_status","office_nationality",
                "office_house_phone","office_office_phone","office_handphone","office_family_name_1","office_family_age_1",
                "office_family_occupation_1","office_family_work_1","office_family_name_2","office_family_age_2","office_family_occupation_2",
                "office_family_work_2","office_family_name_3","office_family_age_3","office_family_occupation_3","office_family_work_3",
                "office_family_name_4","office_family_relationship_4","office_family_age_4","office_family_occupation_4","office_family_work_4",
                "office_family_name_5","office_family_relationship_5","office_family_age_5","office_family_occupation_5","office_family_work_5",
                "office_family_name_6","office_family_relationship_6","office_family_age_6","office_family_occupation_6","office_family_work_6",
                "office_family_name_7","office_family_relationship_7","office_family_age_7","office_family_occupation_7","office_family_work_7",
                "office_interview_1_rating","office_interview_1_remarks","office_interview_2_rating","office_interview_2_remarks",
                "office_interview_3_rating","office_interview_3_remarks","office_interview_4_rating","office_interview_4_remarks",
                "office_interview_5_rating","office_interview_5_remarks","office_interview_6_rating","office_interview_6_remarks",
                "office_additional_comments","office_major_shortcomings","office_first_interviewed_by","office_first_comments","office_first_result",
                "office_second_interviewed_by","office_second_comments","office_second_result","office_reference_spoken_to","office_reference_company",
                "office_reference_relationship","office_reference_date","office_verbal_police_vetting","office_reference_comments","office_vetting_conducted_by",
                "office_vetting_date","office_appointment_start_date","office_appointment_company","office_appointment_department",
                "office_appointment_designation","office_appointment_grade","office_appointment_salary","office_appointment_benefits",
                "office_approved_by","office_affirmed_by","office_executive_approval","office_human_capital"},
        }
        exact, prefixes = macro_fields.get(section, set()), ()
    else:
        exact, prefixes = keys, ()
    def _is_macro_repeat_key(key):
        if not section.startswith("macro_section_"):
            return False
        match = re.match(r"^repeat\d+_row\d+_(.+)$", key)
        if not match:
            return False
        base = match.group(1)
        return base in exact or any(base.startswith(prefix) for prefix in prefixes)

    def _is_macro_family_key(key):
        if section != "macro_section_1":
            return False
        key = str(key)
        return bool(
            re.match(r"^macro_family_\d+_(name|relationship|age|occupation|place_of_work)$", key)
            or re.match(
                r"^(father|mother|spouse|children|brothers|sisters)_(age|occupation|job|place_of_work|work|place|workplace|work_place|placeofwork)$",
                key,
            )
        )

    return {
        key for key in keys
        if key in exact or any(key.startswith(prefix) for prefix in prefixes)
        or _is_macro_repeat_key(key) or _is_macro_family_key(key)
    }



def _save_uploaded_file(app, field_name, uploaded_file):
    if uploaded_file.size > MAX_UPLOAD_SIZE:
        raise ValidationError(f"{uploaded_file.name} is larger than 1 MB.")
    ext = Path(uploaded_file.name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValidationError(f"File type {ext or 'unknown'} is not allowed.")
    return ApplicationFile.objects.create(application=app, file=uploaded_file, field_name=field_name)


def _merge_section(saved_data, section, data):
    if section:
        old = saved_data.get(section)
        if not isinstance(old, dict):
            old = {}
        old.update(data)
        saved_data[section] = old
    else:
        saved_data.update(data)
    return saved_data


def _prefill_form_type(app):
    data = app.data if isinstance(app.data, dict) else {}
    for section, form_type in (("raddish_application", "raddish"), ("nevigate_application", "nevigate"), ("macro_section_1", "macro_kiosk"), ("personal_information", "insitemy"), ("tecforte_application", "tecforte")):
        if section in data:
            return form_type
    onboarding = HROnboardingForm.objects.filter(Q(company_name__iexact=app.company.name) | Q(hr_user__profile__company_name__iexact=app.company.name), status="ready").exclude(connected_form_slug="").order_by("-ready_at", "-pk").first()
    if onboarding:
        return onboarding.connected_form_slug
    name = app.company.name.casefold()
    for fragment, form_type in (("raddish", "raddish"), ("nevigate", "nevigate"), ("tecforte", "tecforte"), ("insite", "insitemy"), ("macro", "macro_kiosk")):
        if fragment in name:
            return form_type
    return ""


def _prefill_has_value(value):
    if isinstance(value, list):
        return any(_prefill_has_value(item) for item in value)
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().casefold() not in {"please select", "select", "n/a", "-"}
    return value is not None and value != [] and value != {}


def _prefill_safe_data(value):
    if isinstance(value, dict):
        return {
            key: _prefill_safe_data(item) for key, item in value.items()
            if not key.startswith(("_", "name__", "nric__", "macro_doc_", "file_"))
            and not any(part in key.casefold() for part in ("consent", "signature", "declaration", "upload", "document", "photo", "attachment", "token", "confirm", "agree", "submitted", "completed", "checkdefault"))
            and key.split("__")[0] not in {"action", "date", "dateapplied", "pdpa_date", "appname", "appplace", "final_submit", "csrfmiddlewaretoken", "saved_sections", "completed_sections"}
            and _prefill_has_value(item)
        }
    if isinstance(value, list):
        return [_prefill_safe_data(item) for item in value]
    if isinstance(value, str) and (value.startswith("data:") or value.startswith("/media/")):
        return ""
    return deepcopy(value)


def _prefill_merge(target, source, overwrite=False):
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _prefill_merge(target[key], value, overwrite)
        elif overwrite or key not in target or not _prefill_has_value(target[key]):
            target[key] = deepcopy(value)
    return target


def _prefill_field_groups():
    groups = []
    tec_map = {"name": "full_name", "email": "e_mail", "dob": "birthdate", "gender": "race", "nationality": "nationality"}
    for key in ("name", "email", "dob", "gender", "nationality"):
        groups.append({
            "insitemy": ("personal_information", key),
            "macro_kiosk": ("macro_section_1", key),
            "raddish": ("raddish_application", key),
            "nevigate": ("nevigate_application", key),
            "tecforte": ("tecforte_application", tec_map[key]),
        })
    groups.extend([
        {"insitemy": ("personal_information", "passportnumber"), "macro_kiosk": ("macro_section_1", "passportnumber"), "raddish": ("raddish_application", "nric"), "nevigate": ("nevigate_application", "nric"), "tecforte": ("tecforte_application", "i_c_no_new")},
        {"insitemy": ("personal_information", "passportnumber"), "raddish": ("raddish_application", "passportnumber"), "nevigate": ("nevigate_application", "passportnumber"), "tecforte": ("tecforte_application", "i_c_no_new")},
        {"insitemy": ("personal_information", "phone"), "macro_kiosk": ("macro_section_1", "nationality_4"), "tecforte": ("tecforte_application", "tel_mobile")},
        {"insitemy": ("personal_information", "marital_status"), "macro_kiosk": ("macro_section_1", "marital"), "tecforte": ("tecforte_application", "marital_status")},
        {"insitemy": ("personal_information", "permanent_address"), "macro_kiosk": ("macro_section_1", "address"), "tecforte": ("tecforte_application", "address")},
        {"insitemy": ("personal_information", "residential_address"), "macro_kiosk": ("macro_section_1", "address_2"), "tecforte": ("tecforte_application", "home_address")},
        # Raddish has separate home/correspondence contact fields. Keep these mappings
        # Raddish-only so the existing company field names and prefill rules stay untouched.
        {"raddish": ("raddish_application", "correspondence_address")},
        {"raddish": ("raddish_application", "home_telephone")},
        {"raddish": ("raddish_application", "correspondence_telephone")},
        {"raddish": ("raddish_application", "marital")},
        {"raddish": ("raddish_application", "epfnumber")},
        {"raddish": ("raddish_application", "socsonumber")},
        {"raddish": ("raddish_application", "agemother")},
        {"raddish": ("raddish_application", "education_institution_1")},
        {"raddish": ("raddish_application", "education_highest_standard_1")},
        {"raddish": ("raddish_application", "education_date_joined_1")},
        {"raddish": ("raddish_application", "education_date_graduated_1")},
        {"raddish": ("raddish_application", "professional_qualification_1")},
        {"raddish": ("raddish_application", "professional_qualification_year_from_1")},
        {"raddish": ("raddish_application", "professional_qualification_year_to_1")},
        {"raddish": ("raddish_application", "professional_body_1")},
        {"raddish": ("raddish_application", "membership_position_1")},
        {"raddish": ("raddish_application", "membership_date_admitted_1")},
        {"raddish": ("raddish_application", "employer_name_1")},
        {"raddish": ("raddish_application", "employer_address_1")},
        {"raddish": ("raddish_application", "employer_business_1")},
        {"raddish": ("raddish_application", "employment_work_1")},
        {"raddish": ("raddish_application", "last_drawn_salary_1")},
        {"raddish": ("raddish_application", "reason_for_leaving_1")},
        {"raddish": ("raddish_application", "current_job_role_responsibilities")},
        {"raddish": ("raddish_application", "leisure_activities")},
        {"raddish": ("raddish_application", "additional_information")},
        {"raddish": ("raddish_application", "ref2name")},
        {"raddish": ("raddish_application", "ref2pos")},
        {"raddish": ("raddish_application", "ref2com")},
        {"raddish": ("raddish_application", "ref2email")},
        {"raddish": ("raddish_application", "ref2phone")},
        {"raddish": ("raddish_application", "ref2relationship")},
        {"raddish": ("raddish_application", "raddish_know_company")},
        {"raddish": ("raddish_application", "raddish_friends_relatives")},
        {"raddish": ("raddish_application", "raddish_serious_offence")},
        {"raddish": ("raddish_application", "raddish_dismissed")},
        {"raddish": ("raddish_application", "raddish_serious_illness")},
        {"raddish": ("raddish_application", "raddish_available_start_date")},
        {"raddish": ("raddish_application", "raddish_expected_salary")},
        {"insitemy": ("employment_expectations", "expectedsalary"), "macro_kiosk": ("macro_section_4", "lastsalary_2"), "tecforte": ("tecforte_application", "expected_salary")},
    ])
    for number in (1, 2):
        for suffix in ("name", "pos", "com", "email", "phn"):
            # Raddish/Nevigate rename duplicate control names by DOM order:
            # Reference 2 becomes ``ref1<field>__2``, but ``ref1phn`` appears
            # twice per reference (phone + relationship), so Reference 2's
            # phone is ``ref1phn__3``.
            dynamic_field = f"ref1{suffix}" if number == 1 else ("ref1phn__3" if suffix == "phn" else f"ref1{suffix}__2")
            groups.append({
                "insitemy": ("reference", f"ref{number}{suffix}"),
                "macro_kiosk": ("macro_section_4", f"ref1{suffix}" + ("_2" if number == 2 else "")),
                "raddish": ("raddish_application", dynamic_field),
                "nevigate": ("nevigate_application", dynamic_field),
            })
    return groups


def _candidate_defaults(app):
    """Return only safe, genuinely common identity defaults for a new form."""
    form_type = _prefill_form_type(app)
    sections = {
        "insitemy": {"personal_information", "employment_expectations", "reference", "employment_history", "education", "general_information"},
        "macro_kiosk": {"macro_section_1", "macro_section_2", "macro_section_3", "macro_section_4"},
        "raddish": {"raddish_application"},
        "nevigate": {"nevigate_application"},
        "tecforte": {"tecforte_application"},
    }
    defaults = {}
    previous = JobApplication.objects.filter(
        candidate_id=app.candidate_id,
        status__in={"submitted", "reviewed", "shortlisted", "rejected"},
    ).exclude(pk=app.pk).select_related("company").annotate(
        prefill_timestamp=Coalesce("submitted_at", "updated_at"),
    ).order_by("-prefill_timestamp", "-pk")
    groups = _prefill_field_groups()
    identity_section = {"insitemy": "personal_information", "macro_kiosk": "macro_section_1", "raddish": "raddish_application", "nevigate": "nevigate_application", "tecforte": "tecforte_application"}.get(form_type)
    age_source_dates = {}
    for old in previous:
        if not isinstance(old.data, dict):
            continue
        old_type = _prefill_form_type(old)
        safe = _prefill_safe_data(old.data)
        if old_type == form_type and identity_section:
            source_section = safe.get(identity_section, {})
            if isinstance(source_section, dict):
                for key, value in source_section.items():
                    if key.startswith("age") and _prefill_has_value(value) and key not in age_source_dates:
                        age_source_dates[key] = old.prefill_timestamp
        if old_type == form_type:
            _prefill_merge(defaults, {key: value for key, value in safe.items() if key in sections.get(form_type, set())})
            review_fields = {
                "insitemy": {
                    "consent": {"consentname", "appname", "nric"},
                    "declaration": {"declaration_appname", "appplace"},
                    "iq_test": {f"iq_q{number}" for number in range(1, 6)} | {f"iq_response_{number}" for number in range(1, 8)},
                },
                "macro_kiosk": {
                    "macro_section_5": {"macro_5_yourname", "macro_5_name", "macro_5_nric", "nric"},
                    "macro_section_7": {"macro_7_name", "macro_7_nric"},
                },
                "raddish": {"raddish_application": {"declaration_name", "declaration_nric"}},
                "nevigate": {"nevigate_application": {"declaration_name", "declaration_nric", "pdpa_name", "pdpa_nric"}},
            }
            for section, allowed in review_fields.get(form_type, {}).items():
                source = old.data.get(section, {})
                if not isinstance(source, dict):
                    continue
                reusable = {key: _prefill_safe_data(value) for key, value in source.items() if key in allowed and _prefill_has_value(value)}
                if reusable:
                    _prefill_merge(defaults, {section: reusable})
        for group in groups:
            if old_type not in group or form_type not in group:
                continue
            source_section, source_field = group[old_type]
            source = safe.get(source_section, {})
            if not isinstance(source, dict):
                continue
            value = source.get(source_field, safe.get(source_field))
            if not _prefill_has_value(value):
                aliases = {"name": ("full_name",), "dob": ("date_of_birth",), "passportnumber": ("passport_no",), "nric": ("nric_no",), "marital_status": ("marital",)}
                # Raddish-only aliases keep prefill working for applications saved
                # before the Raddish field-name cleanup. Other company forms are untouched.
                if form_type == "raddish" and old_type == "raddish":
                    aliases.update({
                        "correspondence_address": ("address__2", "address"),
                        "home_telephone": ("Telephone",),
                        "correspondence_telephone": ("Telephone__2",),
                        "agemother": ("agefather__2", "agefather"),
                        "ref2name": ("ref1name__2",),
                        "ref2pos": ("ref1pos__2",),
                        "ref2com": ("ref1com__2",),
                        "ref2email": ("ref1email__2",),
                        "ref2phone": ("ref1phn__3",),
                        "ref2relationship": ("ref1phn__4",),
                    })
                value = next((source[key] for key in aliases.get(source_field, ()) if _prefill_has_value(source.get(key))), value)
            if _prefill_has_value(value):
                destination_section, destination_field = group[form_type]
                if old_type == "insitemy" and source_field == "passportnumber" and form_type != "insitemy":
                    is_nric = bool(re.fullmatch(r"\d{12}", re.sub(r"[\s-]", "", str(value))))
                    needs_nric = form_type == "macro_kiosk" or destination_field == "nric"
                    if needs_nric != is_nric:
                        continue
                _prefill_merge(defaults, {destination_section: {destination_field: value}})
    if identity_section:
        section_defaults = defaults.get(identity_section)
        if isinstance(section_defaults, dict):
            from datetime import datetime as _dt, date as _date
            dob_age = None
            dob_text = str(section_defaults.get("dob", "") or "").strip()
            born = None
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    born = _dt.strptime(dob_text, fmt).date()
                    break
                except (ValueError, TypeError):
                    continue
            if born is not None:
                today = _date.today()
                dob_age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
                if 0 <= dob_age <= 120:
                    section_defaults["age"] = str(dob_age)
            if dob_age is None:
                for key, source_date in age_source_dates.items():
                    value = section_defaults.get(key)
                    if value in (None, "") or not str(value).strip().isdigit() or not source_date:
                        continue
                    today = _date.today()
                    elapsed = today.year - source_date.year - ((today.month, today.day) < (source_date.month, source_date.day))
                    if elapsed > 0:
                        section_defaults[key] = str(int(str(value).strip()) + elapsed)
        identity = {"name": normalize_person_name(app.candidate.full_name), "email": app.candidate.email}
        if form_type == "insitemy":
            identity["phone"] = app.candidate.phone
        elif form_type == "macro_kiosk":
            identity["nationality_4"] = app.candidate.phone
        elif form_type == "tecforte":
            identity["tel_mobile"] = app.candidate.phone
        _prefill_merge(defaults, {identity_section: {key: value for key, value in identity.items() if _prefill_has_value(value)}})
    return _prefill_merge(defaults, app.data if isinstance(app.data, dict) else {}, overwrite=True)


MACRO_REQUIRED_FIELDS = {
    "macro_section_1": (
        "name", "address", "address_2", "dob", "age", "gender", "dob_2",
        "email", "passportnumber", "marital", "nationality", "nationality_4",
    ),
    "macro_section_2": (
        "datefrom", "dateto", "height", "location", "superior", "position",
        "ssalary", "esalary", "reasons",
    ),
    "macro_section_3": ("yearfrom", "yearto", "qualification"),
    "macro_section_4": (
        "lastsalary_2", "expectedsalary", "ref1name", "ref1pos", "ref1com",
        "ref1phn", "ref1name_2", "ref1pos_2", "ref1com_2",
        "ref1phn_2", "dateapplied", "macro_driving_licence",
    ),
    "macro_section_5": ("macro_5_yourname", "macro_5_nric", "macro_5_name", "macro_5_date", "nric", "macro_5_consent"),
    "macro_section_6": ("macro_6_text_1",),
    "macro_section_7": ("macro_7_name", "macro_7_nric", "macro_7_date", "macro_7_consent"),
}

MACRO_NUMERIC_FIELDS = {
    "age", "nationality_2", "nationality_3", "nationality_4",
    "ssalary", "esalary", "lastsalary_2",
    "ref1phn", "ref1phn_2",
}


def _normalise_nric(value):
    """Compare NRIC/ID values consistently (ignore spaces/hyphens/case)."""
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _macro_section_validation(app, section, section_data, request=None, data_context=None):
    """Return validation errors for a single Macro Kiosk section."""
    errors = []
    required = MACRO_REQUIRED_FIELDS.get(section, ())

    for field_name in required:
        value = section_data.get(field_name, "")
        if isinstance(value, (list, tuple)):
            value = next((str(v).strip() for v in value if str(v).strip()), "")
        if not str(value or "").strip():
            errors.append(f"{field_name.replace('_', ' ').title()} is required.")

    if section == "macro_section_1":
        # Passport photo is required only until one has already been saved for
        # this application. This is what makes refresh/re-edit work correctly.
        has_photo = app.files.filter(field_name="macro_doc_1_1").exists()
        new_photo = bool(request and request.FILES.get("macro_doc_1_1"))
        if not has_photo and not new_photo:
            errors.append("Passport size photo is required.")

        position = str(section_data.get("position_applied", "") or "").strip()
        allowed_positions = {
            "Analyst Programmer (Java / .Net)",
            "Product / Project Manager",
            "Business Manager / Sales / Marketing",
            "Finance / HR / Admin",
            "RPA Developer",
            "Consultant",
            "Designer",
            "Others",
        }
        if position not in allowed_positions:
            errors.append("Please select exactly one position applied for.")

        age = str(section_data.get("age", "")).strip()
        if age and (not age.isdigit() or not 18 <= int(age) <= 100):
            errors.append("Age must be a whole number between 18 and 100.")

        for field_name in ("nationality_2", "nationality_3", "nationality_4"):
            value = str(section_data.get(field_name, "")).strip()
            if value and not value.isdigit():
                label = {"nationality_2": "House Phone No.", "nationality_3": "Office Phone No.", "nationality_4": "Handphone No."}[field_name]
                errors.append(f"{label} must contain numbers only.")

        email = str(section_data.get("email", "")).strip()
        if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            errors.append("Please enter a valid email address.")

        # One candidate may apply to multiple companies/applications with the
        # same NRIC. A different candidate may not reuse that NRIC.
        nric_raw = str(section_data.get("passportnumber") or "").strip()
        nric = _normalise_nric(nric_raw)
        if nric and not re.fullmatch(r"\d{6}-\d{2}-\d{4}", nric_raw):
            errors.append("Identity Card No. must contain exactly 12 digits in the format 000000-00-0000.")
        if nric:
            for other in JobApplication.objects.exclude(pk=app.pk).exclude(candidate_id=app.candidate_id).only("id", "candidate_id", "data"):
                other_data = other.data if isinstance(other.data, dict) else {}
                other_macro = other_data.get("macro_section_1", {})
                if isinstance(other_macro, dict) and _normalise_nric(other_macro.get("passportnumber")) == nric:
                    errors.append("This NRIC/ID number is already registered to another candidate.")
                    break

    elif section == "macro_section_2":
        for field_name in ("ssalary", "esalary"):
            value = str(section_data.get(field_name, "")).strip()
            if value and not value.isdigit():
                errors.append("Salary fields must contain numbers only.")
        start = str(section_data.get("datefrom", "")).strip()
        end = str(section_data.get("dateto", "")).strip()
        if start and end and start > end:
            errors.append("Date To must be on or after Date From.")

    elif section == "macro_section_3":
        start = str(section_data.get("yearfrom", "")).strip()
        end = str(section_data.get("yearto", "")).strip()
        if start and end and start > end:
            errors.append("End date must be on or after start date.")

    elif section == "macro_section_4":
        # MacroKiosk: every General Information Yes/No question must be answered.
        physical_choice = str(section_data.get("macro_physical_impairment") or section_data.get("macro_4_checkbox_1") or section_data.get("macro_4_checkbox_2") or "").strip()
        if physical_choice not in {"Yes", "No"}:
            errors.append("Please select Yes or No for the physical impairment question.")
        if physical_choice == "Yes" and not str(section_data.get("elaborate", "") or "").strip():
            errors.append("Please provide details for the physical impairment.")

        general_questions = (
            ("macro_4_checkbox_3", "macro_4_checkbox_4", "serious or contagious illness", "elaborate_2"),
            ("macro_4_checkbox_5", "macro_4_checkbox_6", "previous service with this Company", "elaborate_3"),
            ("macro_4_checkbox_7", "macro_4_checkbox_8", "relationship with Company staff", "elaborate_4"),
            ("macro_4_checkbox_9", "macro_4_checkbox_10", "dismissal or suspension", "elaborate_5"),
            ("macro_4_checkbox_11", "macro_4_checkbox_12", "criminal conviction", "elaborate_6"),
            ("macro_4_checkbox_13", "macro_4_checkbox_14", "bankruptcy", "elaborate_7"),
            ("macro_4_checkbox_15", "macro_4_checkbox_16", "private business engagement", "elaborate_8"),
            ("macro_4_checkbox_17", "macro_4_checkbox_18", "illegal drug use", "elaborate_9"),
        )
        for yes_field, no_field, label, detail_field in general_questions:
            yes_value = str(section_data.get(yes_field, "") or "").strip()
            no_value = str(section_data.get(no_field, "") or "").strip()
            choice = "Yes" if yes_value == "Yes" else "No" if no_value == "No" else ""
            if choice not in {"Yes", "No"}:
                errors.append(f"Please select Yes or No for the {label} question.")
            elif choice == "Yes" and not str(section_data.get(detail_field, "") or "").strip():
                errors.append(f"Please provide details for the {label} question.")

        driving_choice = str(section_data.get("macro_driving_licence", "") or "").strip()
        if driving_choice not in {"Yes", "No"}:
            errors.append("Please select Yes or No for the valid driving licence question.")
        elif driving_choice == "Yes" and not str(section_data.get("elaborate_10", "") or "").strip():
            errors.append("Please provide the driving licence class.")
        declaration_signature = str(section_data.get("macro_declaration_signature", "") or "").strip()
        has_declaration_signature_file = app.files.filter(field_name__in=(
            "macro_declaration_signature", "macro_doc_4_1", "applicant_signature"
        )).exists()
        new_declaration_signature_file = bool(request and any(
            request.FILES.get(field_name)
            for field_name in ("macro_declaration_signature", "macro_doc_4_1", "applicant_signature")
        ))
        has_declaration_signature_data = declaration_signature.startswith("data:image/") and len(declaration_signature) <= 1500000
        if not (has_declaration_signature_file or new_declaration_signature_file or has_declaration_signature_data):
            errors.append("Please create or upload your applicant declaration signature.")
        for field_name in ("lastsalary_2", "ref1phn", "ref1phn_2"):
            value = str(section_data.get(field_name, "")).strip()
            if value and not value.isdigit():
                errors.append(f"{field_name.replace('_', ' ').title()} must contain numbers only.")
        for field_name in ("ref1email", "ref1email_2"):
            value = str(section_data.get(field_name, "")).strip()
            if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                errors.append("Please enter a valid reference email address.")

    elif section == "macro_section_5":
        background_signature = str(section_data.get("macro_background_signature", "") or "").strip()
        has_signature_file = app.files.filter(field_name="macro_doc_5_1").exists()
        new_signature_file = bool(request and request.FILES.get("macro_doc_5_1"))
        has_drawn_signature = background_signature.startswith("data:image/") and len(background_signature) <= 1500000
        if not (has_signature_file or new_signature_file or has_drawn_signature):
            errors.append("Please create or upload the background check consent signature.")
        elif background_signature and not has_drawn_signature:
            errors.append("Please upload a valid background check consent signature image.")

        section_nric = _normalise_nric(section_data.get("macro_5_nric"))
        declared = _normalise_nric(section_data.get("nric"))
        source_data = data_context if isinstance(data_context, dict) else (app.data if isinstance(app.data, dict) else {})
        personal = source_data.get("macro_section_1", {})
        personal_nric = _normalise_nric(personal.get("passportnumber") if isinstance(personal, dict) else "")

        # Personal Information is the single source of truth for the candidate ID.
        # Background Check and HR PDPA must contain exactly the same normalized NRIC/ID.
        if personal_nric:
            if section_nric != personal_nric:
                errors.append("NRIC/Passport No. must match the NRIC/ID used in Personal Information.")
            if declared != personal_nric:
                errors.append("NRIC/Passport No. must match the NRIC/ID used in Personal Information.")

    elif section == "macro_section_7":
        section_nric = _normalise_nric(section_data.get("macro_7_nric"))
        source_data = data_context if isinstance(data_context, dict) else (app.data if isinstance(app.data, dict) else {})
        personal = source_data.get("macro_section_1", {})
        personal_nric = _normalise_nric(personal.get("passportnumber") if isinstance(personal, dict) else "")
        if personal_nric and section_nric != personal_nric:
            errors.append("NRIC/ID No. must match the NRIC/ID used in Personal Information.")

    return list(dict.fromkeys(errors))



def _validate_final_application(app, data, request=None):
    errors = []
    if is_macro_kiosk_application(app):
        for macro_section in (
            "macro_section_1", "macro_section_2", "macro_section_3",
            "macro_section_4", "macro_section_5", "macro_section_6",
            "macro_section_7",
        ):
            section_data = data.get(macro_section, {}) if isinstance(data.get(macro_section), dict) else {}
            errors.extend(_macro_section_validation(app, macro_section, section_data, request=request, data_context=data))
        return list(dict.fromkeys(errors))
    personal = data.get("personal_information", {}) if isinstance(data.get("personal_information"), dict) else {}
    consent = data.get("consent", {}) if isinstance(data.get("consent"), dict) else {}
    declaration = data.get("declaration", {}) if isinstance(data.get("declaration"), dict) else {}
    reference = data.get("reference", {}) if isinstance(data.get("reference"), dict) else {}
    expectations = data.get("employment_expectations", {}) if isinstance(data.get("employment_expectations"), dict) else {}
    if not (personal.get("name") or personal.get("full_name")):
        errors.append("Personal Information: Name is required.")
    if not personal.get("email"):
        errors.append("Personal Information: Email is required.")
    if is_insitemy_application(app):
        if not consent.get("consentname") and not consent.get("appname"):
            errors.append("Consent Form: applicant name is required.")
        if not declaration.get("declaration_appname") or not declaration.get("dateapplied"):
            errors.append("Applicant Declaration: applicant name and date are required.")
        if not reference.get("ref1name"):
            errors.append("Reference Details: at least one reference is required.")
        expectation_values = [str(value).strip().lower() for value in expectations.values() if value is not None]
        if not expectation_values or all(value in {"", "please select"} for value in expectation_values):
            errors.append("Employment Expectations: please complete the section.")
        if not app.files.exists():
            errors.append("Document Submission: at least one document is required.")
    return errors

def _dynamic_form_fields(app):
    section = f"{application_form_slug(app)}_application"
    data = app.data if isinstance(app.data, dict) else {}
    values = data.get(section, data)
    if not isinstance(values, dict):
        values = {}
    labels = values.get("_field_labels", {})
    if not isinstance(labels, dict):
        labels = {}
    fields = []
    for key, value in values.items():
        if key.startswith("_") or key in IGNORED_POST_FIELDS | {"action"}:
            continue
        display = _stringify_app_value(value)
        if not display:
            continue
        label = str(labels.get(key) or key.replace("__", " ").replace("_", " ").title())
        context = ""
        if " - " in label:
            context, label = (part.strip() for part in label.split(" - ", 1))
        if display == "true":
            display = "Yes"
        fields.append({"key": key, "label": label, "value": display, "context": context})
    return fields


def _dynamic_section_image(title):
    lowered = (title or "").lower()
    if "family" in lowered:
        return "family.png"
    if "language" in lowered:
        return "language.png"
    if "education" in lowered or "academic" in lowered:
        return "college.png"
    if "qualification" in lowered or "training" in lowered:
        return "education.png"
    if "membership" in lowered or "societies" in lowered or "club" in lowered:
        return "membership.png"
    if "computer" in lowered or "software" in lowered or "skill" in lowered:
        return "computer.png"
    if "leisure" in lowered or "activit" in lowered or "interest" in lowered or "hobb" in lowered:
        return "hobbies.png"
    if "award" in lowered:
        return "trophy.png"
    if "reference" in lowered:
        return "reference-details.png"
    if "document" in lowered or "attachment" in lowered:
        return "document-submission.png"
    if "declaration" in lowered or "consent" in lowered or "pdpa" in lowered:
        return "declaration.png"
    if "employment" in lowered or "job role" in lowered or "responsibilit" in lowered or "experience" in lowered:
        return "experience.png"
    if "notice" in lowered:
        return "calendar.png"
    if "application for" in lowered or "position" in lowered:
        return "position-applied.png"
    if "personal" in lowered or "particular" in lowered:
        return "personal-details.png"
    return "others.png"


def _dynamic_field_groups(app):
    """Group submitted fields by card section, in first-seen order.

    The stored label context can repeat non-consecutively (fields inside
    nested cards or table rows pick the nearest element), so group by the
    normalized title instead of consecutive runs.
    """
    groups = {}
    order = []
    language_contexts = {"bahasa malaysia", "english", "madarin", "mandarin", "tamil", "telugu", "language / dialects", "language proficiency"}
    generic_language = {"language / dialects", "language proficiency"}
    for field in _dynamic_form_fields(app):
        context = (field["context"] or "").split("\n")[0].strip()
        title = context or "Application Details"
        if context.lower() in language_contexts:
            field = dict(field)
            if field["key"].startswith("others"):
                field["label"] = "Language / Dialect"
            else:
                field["label"] = f"{context} - {field['label']}"
            title = "Language Proficiency"
        if title not in groups:
            groups[title] = {"title": title, "image": _dynamic_section_image(title), "fields": []}
            order.append(title)
        groups[title]["fields"].append(field)
    return [groups[title] for title in order]


def _dynamic_candidate_application(request, app, invitation, slug):
    from datetime import date
    from django.core.validators import validate_email
    section = f"{slug}_application"
    template = "core/Raddish.html" if slug == "raddish" else "core/Nevigate.html"
    values = _candidate_defaults(app).get(section, {})
    errors = []
    if request.method == "POST":
        submitted = {
            key: items if len(items) > 1 else items[0]
            for key, items in request.POST.lists()
            if key not in IGNORED_POST_FIELDS | {"action", "_field_labels"} and not key.startswith("_")
        }
        values.update(submitted)
        try:
            labels = json.loads(request.POST.get("_field_labels", "{}"))
            if not isinstance(labels, dict):
                raise ValueError
            values["_field_labels"] = {key: value[:250] for key, value in labels.items() if isinstance(value, str) and key in values}
            repeats = json.loads(request.POST.get("_repeat_counts", "{}"))
            if not isinstance(repeats, dict) or any(not re.fullmatch(r"repeat\d+", key) or type(count) is not int or not 0 <= count <= 20 for key, count in repeats.items()):
                raise ValueError
            values["_repeat_counts"] = repeats
        except (ValueError, TypeError):
            errors.append("Invalid form field labels. Please reload the page and try again.")
        final = request.POST.get("final_submit") == "true" or request.POST.get("action") == "submit"
        for key, value in values.items():
            if key.startswith("_"):
                continue
            items = value if isinstance(value, list) else [value]
            for item in items:
                if not item:
                    continue
                if re.search(r"(?:^|_)(?:email|ref\d+email)(?:__?\d+)?$", key, re.I):
                    try:
                        validate_email(item)
                    except ValidationError:
                        errors.append(f"{key}: enter a valid email address.")
                legacy_date_key = re.fullmatch(r"(?:repeat\d+_row\d+_)?(?:yearfrom|yearto|datefrom|dateto)(?:__\d+)?", key)
                nevigate_date_key = slug == "nevigate" and re.fullmatch(r"(?:repeat\d+_row\d+_)?(?:technical_month_year_from|technical_month_year_to|membership_month_year_from|membership_month_year_to)(?:__\d+)?", key)
                if key in {"dob", "declaration_date", "pdpa_date", "available_start_date"} or legacy_date_key or nevigate_date_key:
                    try:
                        date.fromisoformat(item)
                    except (ValueError, TypeError):
                        errors.append(f"{key}: enter a valid date.")
        uploads = [(key, file) for key, files in request.FILES.lists() for file in files]
        for key, file in uploads:
            if len(key) > 100 or file.size > MAX_UPLOAD_SIZE or Path(file.name).suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
                errors.append(f"{file.name}: use a PDF, DOC/DOCX, JPG, PNG or WebP file no larger than 1 MB.")
        if final:
            required = {"name": "Full name", "email": "Email", "position_applied": "Position applied for", "declaration_name": "Declaration name", "declaration_nric": "Declaration NRIC/passport", "declaration_date": "Declaration date"}
            if slug == "nevigate":
                required.update(pdpa_name="PDPA name", pdpa_nric="PDPA NRIC/passport", pdpa_date="PDPA date")
            for key, label in required.items():
                if not isinstance(values.get(key), str) or not values[key].strip():
                    errors.append(f"{label} is required.")
            for key in ("declaration_confirmed", "pdpa_confirmed") if slug == "nevigate" else ("declaration_confirmed",):
                if not isinstance(values.get(key), str) or values[key] not in {"true", "on", "1"}:
                    errors.append(f"Please accept the {'PDPA consent' if key == 'pdpa_confirmed' else 'applicant declaration'}.")
            for field in ("applicant_signature", "pdpa_signature") if slug == "nevigate" else ("applicant_signature",):
                if not any(key == field for key, file in uploads) and not app.files.filter(field_name=field).exists():
                    errors.append(f"{field.replace('_', ' ').title()} is required.")
        if not errors:
            with transaction.atomic():
                locked = JobApplication.objects.select_for_update().get(pk=app.pk)
                if locked.status not in {"invited", "draft"} or invitation.completed_at:
                    return redirect("application_detail", pk=app.pk)
                data = locked.data if isinstance(locked.data, dict) else {}
                data[section] = values
                locked.data = data
                for field, file in uploads:
                    _save_uploaded_file(locked, field, file)
                if final:
                    locked.status = "submitted"
                    locked.submitted_at = timezone.now()
                    invitation.completed_at = locked.submitted_at
                    invitation.save(update_fields=["completed_at"])
                locked.save(update_fields=["data", "status", "submitted_at", "updated_at"])
                if not locked.audit_trails.filter(action="application_filled").exists():
                    _audit_event(request, locked, "application_filled")
                if final:
                    _audit_event(request, locked, "submitted")
            if final:
                subject = f"{app.company.name} employment application submitted"
                body = f"A candidate submitted the {app.company.name} employment form. Application ID: {app.pk}. Please sign in to eDocs to review it."
                _notify_hr_company(app.company, "Employment application submitted", body, app, reverse("received_applications"))
                for user in _hr_users_for_company(app.company):
                    if not user.is_active or not user.email:
                        continue
                    try:
                        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
                        EmailLog.objects.create(recipient=user.email, subject=subject, success=True)
                    except Exception as exc:
                        EmailLog.objects.create(recipient=user.email, subject=subject, success=False, error=str(exc))
                messages.success(request, "Your employment application has been submitted successfully.")
                return redirect("submitted_applications")
            messages.success(request, "Your application draft has been saved.")
            return redirect("candidate_application", token=invitation.token)
    uploaded_files = list(app.files.all().order_by("uploaded_at", "id"))
    if slug == "raddish":
        def _raddish_upload_match(*tokens):
            for item in reversed(uploaded_files):
                field_name = re.sub(r"[^a-z0-9]", "", str(getattr(item, "field_name", "") or "").casefold())
                filename = re.sub(r"[^a-z0-9]", "", Path(getattr(item.file, "name", "")).name.casefold())
                if any(token in field_name or token in filename for token in tokens):
                    return item
            return None
        signature_file = _raddish_upload_match("applicantsignature", "signatureofapplicant", "declarationsignature")
        passport_photo_file = _raddish_upload_match("passportphoto", "passportsizephoto", "candidatephoto")
        return render(request, template, {
            "application": app, "form_saved_data": values, "form_errors": errors,
            "uploaded_files": uploaded_files, "signature_file": signature_file,
            "passport_photo_file": passport_photo_file,
        })
    if slug == "nevigate":
        def _nevigate_upload_match(*tokens):
            for item in reversed(uploaded_files):
                field_name = re.sub(r"[^a-z0-9]", "", str(getattr(item, "field_name", "") or "").casefold())
                filename = re.sub(r"[^a-z0-9]", "", Path(getattr(item.file, "name", "")).name.casefold())
                if any(token in field_name or token in filename for token in tokens):
                    return item
            return None
        return render(request, template, {
            "application": app, "form_saved_data": values, "form_errors": errors,
            "uploaded_files": uploaded_files,
            "signature_file": _nevigate_upload_match("applicantsignature", "signatureofapplicant", "declarationsignature"),
            "passport_photo_file": _nevigate_upload_match("nevigatepassportsizephoto"),
            "pdpa_signature_file": _nevigate_upload_match("pdpasignature"),
        })
    return render(request, template, {"application": app, "form_saved_data": values, "form_errors": errors, "uploaded_files": uploaded_files})


@login_required(login_url="/login/")
def candidate_application(request, token):
    invitation = get_object_or_404(
        Invitation.objects.select_related(
            "application__candidate",
            "application__company",
        ),
        token=token,
    )

    app = invitation.application

    # ============================================================
    # CANDIDATE ACCESS CHECK
    # ============================================================

    if get_role(request.user) != "candidate":
        messages.error(
            request,
            "Only a candidate account can complete this application.",
        )
        return redirect("dashboard")

    candidate = candidate_for_user(request.user)

    if not candidate or candidate.pk != app.candidate_id:
        messages.error(
            request,
            "This invitation is not assigned to your candidate account.",
        )
        return redirect("dashboard")

    # ============================================================
    # ALREADY SUBMITTED
    # ============================================================

    if app.status in {"submitted", "reviewed", "shortlisted", "rejected"} or invitation.completed_at:
        if application_form_slug(app) in {"raddish", "nevigate"}:
            return redirect("application_detail", pk=app.pk)
        return render(
            request,
            "core/submitted-application.html",
            {
                "candidate_submission": True,
                "application": app,
            },
        )

    # ============================================================
    # MARK INVITATION AS OPENED
    # ============================================================

    if not invitation.opened_at:
        invitation.opened_at = timezone.now()
        invitation.save(
            update_fields=["opened_at"]
        )
        # Record the first opening separately so HR can see the full
        # invitation -> opened -> filled -> submitted flow.
        if not app.audit_trails.filter(action="invite_viewed").exists():
            _audit_event(request, app, "invite_viewed")

    # ============================================================
    # SELECT APPLICATION TEMPLATE
    #
    # Company is a ForeignKey.
    # DO NOT use:
    # JobApplication.INSITEMY
    # JobApplication.MACRO
    # ============================================================

    form_slug = application_form_slug(app)
    if form_slug in {"raddish", "nevigate"}:
        return _dynamic_candidate_application(request, app, invitation, form_slug)

    if is_tecforte_application(app):
        template = "core/TecForte.html"
    elif is_insitemy_application(app):
        template = "core/insitemy.html"
    elif is_macro_kiosk_application(app):
        template = "core/macro-kiosk.html"
    else:
        raise Http404("Application company template not found.")

    saved_data = _candidate_defaults(app)

    # InsiteMY only: keep the candidate's latest applicant signature reusable
    # across later InsiteMY applications. CandidateDocument is already part of
    # the schema, so this does not require a database migration.
    insitemy_candidate_signature = None
    if is_insitemy_application(app):
        insitemy_candidate_signature = (
            CandidateDocument.objects.filter(
                candidate_id=candidate.pk,
                name="InsiteMY Applicant Signature",
            ).order_by("-uploaded_at", "-pk").first()
        )

    # MacroKiosk only: reuse the candidate's previously saved declaration
    # signature when starting another MacroKiosk application.
    if is_macro_kiosk_application(app):
        current_section4 = saved_data.get("macro_section_4", {})
        current_signature = current_section4.get("macro_declaration_signature", "") if isinstance(current_section4, dict) else ""
        current_section5 = saved_data.get("macro_section_5", {})
        current_background_signature = current_section5.get("macro_background_signature", "") if isinstance(current_section5, dict) else ""
        if not current_signature or not current_background_signature:
            previous_macro_apps = (
                JobApplication.objects.filter(candidate_id=app.candidate_id, company__name__icontains="macro")
                .exclude(pk=app.pk).order_by("-updated_at")
            )
            for previous_app in previous_macro_apps:
                previous_data = previous_app.data if isinstance(previous_app.data, dict) else {}
                previous_section4 = previous_data.get("macro_section_4", {})
                previous_signature = previous_section4.get("macro_declaration_signature", "") if isinstance(previous_section4, dict) else ""
                if isinstance(previous_signature, str) and previous_signature.startswith("data:image/"):
                    saved_data.setdefault("macro_section_4", {})["macro_declaration_signature"] = previous_signature
                previous_section5 = previous_data.get("macro_section_5", {})
                previous_background_signature = previous_section5.get("macro_background_signature", "") if isinstance(previous_section5, dict) else ""
                current_section5 = saved_data.get("macro_section_5", {})
                current_background_signature = current_section5.get("macro_background_signature", "") if isinstance(current_section5, dict) else ""
                if not current_background_signature and isinstance(previous_background_signature, str) and previous_background_signature.startswith("data:image/"):
                    saved_data.setdefault("macro_section_5", {})["macro_background_signature"] = previous_background_signature
                if (isinstance(previous_signature, str) and previous_signature.startswith("data:image/")) or (isinstance(previous_background_signature, str) and previous_background_signature.startswith("data:image/")):
                    break

    # ============================================================
    # POST
    # ============================================================

    if request.method == "POST":

        # --------------------------------------------------------
        # CURRENT SECTION
        # --------------------------------------------------------

        section = _section_from_request(request)
        # TecForte is a single-page form. Keep its answers in the dedicated
        # section expected by application_detail and the View Application template.
        if is_tecforte_application(app) and not section:
            section = "tecforte_application"

        # --------------------------------------------------------
        # FINAL SUBMISSION FLAG
        # --------------------------------------------------------

        is_final = (
            request.POST.get(
                "final_submit",
                "",
            ).lower()
            in {"true", "1", "yes", "on"}
        )

        # --------------------------------------------------------
        # COLLECT POST DATA
        # --------------------------------------------------------

        all_post_data = _collect_post_data(request)

        if is_tecforte_application(app):
            allowed_names = set(all_post_data)
        else:
            allowed_names = (
                _section_field_names(
                    section,
                    request,
                )
                if section
                else set(all_post_data)
            )

        section_data = {
            key: value
            for key, value in all_post_data.items()
            if key in allowed_names
        }
        section_data = _macro_section_post_values(request, section, section_data)

        # MacroKiosk only: derive Malaysian IC-related fields from the IC and DOB
        # before saving, so the stored values and generated PDF stay consistent.
        if is_macro_kiosk_application(app) and section == "macro_section_1":
            family_rows_to_save = []
            for family_index in range(1, 21):
                family_prefix = f"macro_family_{family_index}_"
                family_row = {suffix: str(section_data.get(family_prefix + suffix, "") or "").strip() for suffix in ("name", "relationship", "age", "occupation", "place_of_work")}
                if any(family_row.values()):
                    family_rows_to_save.append(family_row)
            # Explicitly blank missing row indices so a removed row cannot
            # survive from an earlier save in the merged application data.
            for family_index in range(1, 21):
                family_prefix = f"macro_family_{family_index}_"
                for suffix in ("name", "relationship", "age", "occupation", "place_of_work"):
                    section_data.setdefault(family_prefix + suffix, "")
            if str(section_data.get("marital", "") or "").strip().casefold() != "married":
                for family_index in range(1, 21):
                    prefix = f"macro_family_{family_index}_"
                    if str(section_data.get(prefix + "relationship", "") or "").strip().casefold() == "spouse":
                        for suffix in ("name", "relationship", "age", "occupation", "place_of_work"):
                            section_data[prefix + suffix] = ""
            family_rows_to_save = []
            for family_index in range(1, 21):
                family_prefix = f"macro_family_{family_index}_"
                # Read the actual submitted row controls directly as well as the
                # filtered section payload, so dynamically added family rows are
                # not lost before they are stored.
                family_row = {
                    suffix: str(
                        request.POST.get(family_prefix + suffix, section_data.get(family_prefix + suffix, "")) or ""
                    ).strip()
                    for suffix in ("name", "relationship", "age", "occupation", "place_of_work")
                }
                if any(family_row.values()):
                    family_rows_to_save.append(family_row)
            section_data["macro_family_rows"] = family_rows_to_save
            raw_ic = re.sub(r"\D", "", str(section_data.get("passportnumber", "") or ""))[:12]
            if raw_ic:
                section_data["passportnumber"] = (
                    raw_ic[:6] + ("-" + raw_ic[6:8] if len(raw_ic) > 6 else "")
                    + ("-" + raw_ic[8:12] if len(raw_ic) > 8 else "")
                )
                if len(raw_ic) == 12:
                    section_data["nationality"] = "Malaysian"
                    section_data["gender"] = "Female" if int(raw_ic[-1]) % 2 == 0 else "Male"
            dob_value = str(section_data.get("dob", "") or "").strip()
            try:
                from datetime import date as _macro_date
                born = _macro_date.fromisoformat(dob_value)
                today = timezone.localdate()
                years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
                section_data["age"] = str(years) if 0 <= years <= 120 else ""
            except (ValueError, TypeError):
                pass

        # ========================================================
        # INSITEMY FINAL SUBMISSION
        #
        # Insitemy has one visual form containing multiple
        # logical sections.
        # ========================================================

        if (
            is_final
            and is_insitemy_application(app)
        ):

            for final_section in (
                "personal_information",
                "iq_test",
                "consent",
                "documents",
                "employment_expectations",
                "reference",
                "declaration",
            ):

                names = _section_field_names(
                    final_section,
                    request,
                )

                section_values = {
                    key: value
                    for key, value in all_post_data.items()
                    if key in names
                }

                if section_values:

                    saved_data = _merge_section(
                        saved_data,
                        final_section,
                        section_values,
                    )

            # Final validation is based on declaration
            section = "declaration"

            section_data = {
                key: value
                for key, value in all_post_data.items()
                if key in _section_field_names(
                    "declaration",
                    request,
                )
            }

        if is_final and is_macro_kiosk_application(app):
            for final_section in (
                "macro_section_1","macro_section_2","macro_section_3",
                "macro_section_4","macro_section_5","macro_section_6","macro_section_7",
            ):
                names = _section_field_names(final_section, request)
                values = {k: value for k, value in all_post_data.items() if k in names}
                values = _macro_section_post_values(request, final_section, values)
                if values:
                    saved_data = _merge_section(saved_data, final_section, values)
            section = "macro_section_7"
            section_data = {
                k: value for k, value in all_post_data.items()
                if k in _section_field_names(section, request)
            }

        # ========================================================
        # FILE VALIDATION
        # ========================================================

        for uploaded in request.FILES.values():

            if uploaded.size > MAX_UPLOAD_SIZE:

                messages.error(
                    request,
                    (
                        f"{uploaded.name} is larger than 1 MB. "
                        "Please choose a smaller file."
                    ),
                )

                target = reverse(
                    "candidate_application",
                    kwargs={
                        "token": invitation.token,
                    },
                )

                return redirect(
                    f"{target}?section={section}"
                )

            if (
                Path(
                    uploaded.name
                ).suffix.lower()
                not in ALLOWED_UPLOAD_EXTENSIONS
            ):

                messages.error(
                    request,
                    (
                        f"{uploaded.name} is not an "
                        "allowed file type."
                    ),
                )

                target = reverse(
                    "candidate_application",
                    kwargs={
                        "token": invitation.token,
                    },
                )

                return redirect(
                    f"{target}?section={section}"
                )

        # ========================================================
        # PERSONAL INFORMATION
        # ========================================================

        if section == "personal_information":

            same = (
                request.POST.get(
                    "same_as_residential",
                    "",
                )
                in {"on", "true", "1", "yes"}
            )

            section_data[
                "same_as_residential"
            ] = same

            if same:

                for suffix in (
                    "address",
                    "city",
                    "state",
                    "country",
                    "pincode",
                ):

                    value = request.POST.get(
                        f"residential_{suffix}",
                        "",
                    )

                    if value:

                        section_data[
                            f"permanent_{suffix}"
                        ] = value

        # ========================================================
        # SERVER-SIDE SECTION VALIDATION
        # ========================================================
        if is_macro_kiosk_application(app) and not is_tecforte_application(app):
            section_errors = _macro_section_validation(
                app, section, section_data, request=request
            )
            if section_errors:
                for error in section_errors:
                    messages.error(request, error)
                target = reverse("candidate_application", kwargs={"token": invitation.token})
                return redirect(f"{target}?section={section}")

        # TecForte-only mandatory-field validation. Other company forms are untouched.
        if is_final and is_tecforte_application(app):
            required_tec = {
                "position_applied_for": "Position Applied For",
                "full_name": "Full Name", "birthdate": "Birthdate",
                "birthplace_city_state": "Birthplace", "age": "Age",
                "i_c_no_new": "I/C No. (New)", "i_c_no_old": "I/C No. (Old)",
                "race": "Race", "marital_status": "Marital Status", "income_tax_no": "Income Tax No.",
                "address": "Contact Address", "tel_mobile": "Mobile number",
                "tec_language_rating_1": "Bahasa Malaysia proficiency",
                "tec_language_rating_2": "English proficiency",
                "expected_salary": "Expected Salary", "date_of_commencement": "Date of Commencement",
                "notice_of_termination": "Notice of Termination",
            }
            missing = [label for key, label in required_tec.items() if not str(section_data.get(key, "") or "").strip()]
            has_present_experience = bool(str(section_data.get("present_position", "") or "").strip() and str(section_data.get("present_organisation", "") or "").strip())
            has_previous_experience = bool(str(section_data.get("previous_position", "") or "").strip() and str(section_data.get("previous_organisation", "") or "").strip())
            if not (has_present_experience or has_previous_experience):
                missing.append("Employment Experience (at least one position and organisation)")
            signature_value = str(section_data.get("signature_of_applicant", "") or "").strip()
            if not signature_value.startswith("data:image/"):
                missing.append("Applicant Signature")
            if missing:
                for label in missing:
                    messages.error(request, f"{label} is required.")
                target = reverse("candidate_application", kwargs={"token": invitation.token})
                return redirect(f"{target}?section=tecforte_application")

        # ========================================================
        # SAVE APPLICATION
        # ========================================================

        with transaction.atomic():

            had_filled_event = app.audit_trails.filter(
                action="application_filled"
            ).exists()

            saved_data = _merge_section(
                saved_data,
                section,
                section_data,
            )

            # TecForte only: keep the candidate's most recent signature for
            # autofill on their next TecForte application (no schema changes).
            if is_tecforte_application(app):
                signature_data = str(section_data.get("signature_of_applicant") or section_data.get("health_declaration_signature") or "").strip()
                signature_match = re.fullmatch(r"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)", signature_data, re.I)
                if signature_match and len(signature_data) <= 1500000:
                    try:
                        signature_bytes = base64.b64decode(re.sub(r"\s+", "", signature_match.group(2)), validate=True)
                        if signature_bytes and len(signature_bytes) <= MAX_UPLOAD_SIZE:
                            old_signature = CandidateDocument.objects.filter(candidate_id=candidate.pk, name="TecForte Applicant Signature").order_by("-uploaded_at", "-pk").first()
                            if old_signature:
                                old_signature.delete()
                            signature_ext = signature_match.group(1).lower()
                            signature_ext = "jpg" if signature_ext == "jpeg" else signature_ext
                            reusable = CandidateDocument(candidate_id=candidate.pk, name="TecForte Applicant Signature")
                            reusable.file.save(f"tecforte_signature.{signature_ext}", ContentFile(signature_bytes), save=True)
                    except (ValueError, OSError):
                        pass

            if section_data and not had_filled_event:
                _audit_event(request, app, "application_filled")

            # ----------------------------------------------------
            # SAVE UPLOADED FILES
            # ----------------------------------------------------

            uploaded_records = []

            for (
                field_name,
                uploaded,
            ) in request.FILES.items():

                if uploaded:

                    saved_file = _save_uploaded_file(
                        app,
                        field_name,
                        uploaded,
                    )

                    uploaded_records.append(
                        {
                            "id": saved_file.id,
                            "field_name": field_name,
                            "filename": saved_file.file.name,
                        }
                    )

                    # InsiteMY only: persist a candidate-level copy of the
                    # uploaded/created signature for subsequent InsiteMY forms.
                    if is_insitemy_application(app) and field_name == "applicant_signature":
                        try:
                            with saved_file.file.open("rb") as signature_source:
                                signature_content = ContentFile(signature_source.read())
                            signature_name = Path(saved_file.file.name).name
                            candidate_signature = CandidateDocument(
                                candidate=candidate,
                                name="InsiteMY Applicant Signature",
                            )
                            candidate_signature.file.save(signature_name, signature_content, save=True)
                            insitemy_candidate_signature = candidate_signature
                        except (OSError, ValueError):
                            # The application upload remains saved; a later
                            # application can still use its own signature.
                            pass

            # MacroKiosk only: the consent signature canvas submits a data URL.
            # Convert it to the same ApplicationFile field used by uploaded signatures.
            if is_macro_kiosk_application(app) and section == "macro_section_5" and not request.FILES.get("macro_doc_5_1"):
                background_signature = str(section_data.get("macro_background_signature") or "").strip()
                signature_match = re.fullmatch(r"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)", background_signature, re.I)
                if signature_match:
                    try:
                        signature_bytes = base64.b64decode(re.sub(r"\s+", "", signature_match.group(2)), validate=True)
                        if signature_bytes and len(signature_bytes) <= 1100000:
                            signature_ext = "jpg" if signature_match.group(1).lower() == "jpeg" else signature_match.group(1).lower()
                            signature_upload = ContentFile(
                                signature_bytes,
                                name=f"macro_personal_data_consent_signature.{signature_ext}",
                            )
                            saved_signature = _save_uploaded_file(app, "macro_doc_5_1", signature_upload)
                            uploaded_records.append({"id": saved_signature.id, "field_name": "macro_doc_5_1", "filename": saved_signature.file.name})
                    except (ValueError, OSError, TypeError, ValidationError):
                        pass

            # If the candidate did not upload a replacement, attach their
            # previously saved InsiteMY signature to this application so the
            # HR view and PDF continue to use the normal ApplicationFile path.
            if is_insitemy_application(app) and is_final:
                has_signature = app.files.filter(field_name="applicant_signature").exists() or any(
                    key == "applicant_signature" for key in request.FILES.keys()
                )
                if not has_signature:
                    reusable_signature = CandidateDocument.objects.filter(
                        candidate_id=candidate.pk,
                        name="InsiteMY Applicant Signature",
                    ).order_by("-uploaded_at", "-pk").first()
                    if reusable_signature:
                        try:
                            with reusable_signature.file.open("rb") as signature_source:
                                signature_content = ContentFile(signature_source.read())
                            signature_copy = ApplicationFile.objects.create(
                                application=app,
                                field_name="applicant_signature",
                            )
                            signature_copy.file.save(
                                Path(reusable_signature.file.name).name,
                                signature_content,
                                save=True,
                            )
                            uploaded_records.append({
                                "id": signature_copy.id,
                                "field_name": "applicant_signature",
                                "filename": signature_copy.file.name,
                            })
                        except (OSError, ValueError):
                            pass

            # ----------------------------------------------------
            # ADD UPLOADED FILES TO SAVED DATA
            # ----------------------------------------------------

            if uploaded_records:

                existing_documents = saved_data.get(
                    "documents",
                    [],
                )

                if not isinstance(
                    existing_documents,
                    list,
                ):

                    existing_documents = []

                existing_documents.extend(
                    uploaded_records
                )

                saved_data[
                    "documents"
                ] = existing_documents

            app.data = saved_data

            # ====================================================
            # UPDATE CANDIDATE INFORMATION
            # ====================================================

            if section == "personal_information":

                name = (
                    section_data.get("name")
                    or section_data.get("full_name")
                )

                phone = section_data.get(
                    "phone"
                )

                email = section_data.get(
                    "email"
                )

                if name:

                    candidate.full_name = (
                        str(name).strip()
                    )

                if phone:

                    candidate.phone = (
                        str(phone).strip()
                    )

                if email:

                    new_email = str(email).strip().lower()

                    if User.objects.exclude(
                        pk=request.user.pk
                    ).filter(email__iexact=new_email).exists():
                        messages.error(
                            request,
                            "That email address is already in use.",
                        )
                    else:
                        candidate.email = new_email
                        request.user.email = new_email
                        request.user.username = new_email
                        request.user.save(
                            update_fields=["email", "username"]
                        )

                candidate.save()

            # ====================================================
            # FINAL SUBMISSION
            # ====================================================

            if is_final:

                errors = [] if is_tecforte_application(app) else _validate_final_application(
                    app,
                    saved_data,
                    request=request,
                )

                if errors:

                    messages.error(
                        request,
                        (
                            "Please complete the required "
                            "sections before submitting."
                        ),
                    )

                    for error in errors:

                        messages.error(
                            request,
                            error,
                        )

                    app.save(
                        update_fields=[
                            "data",
                            "updated_at",
                        ]
                    )

                    return redirect(
                        "candidate_application",
                        token=invitation.token,
                    )

                # ------------------------------------------------
                # MARK APPLICATION AS SUBMITTED
                # ------------------------------------------------

                app.status = "submitted"

                app.submitted_at = timezone.now()

                app.save(
                    update_fields=[
                        "data",
                        "status",
                        "submitted_at",
                        "updated_at",
                    ]
                )
                _audit_event(request, app, "submitted")

                # ------------------------------------------------
                # COMPLETE INVITATION
                # ------------------------------------------------

                invitation.completed_at = timezone.now()

                invitation.active = False

                invitation.save(
                    update_fields=[
                        "completed_at",
                        "active",
                    ]
                )

                # ------------------------------------------------
                # CREATE ROLE-SPECIFIC NOTIFICATIONS
                # ------------------------------------------------

                applicant_name = normalize_person_name(
                    candidate.full_name or candidate.email
                ) or "Candidate"
                application_message = (
                    f"{app.company.name} application from {applicant_name} "
                    "has been completed."
                )
                _notify_hr_company(
                    app.company, "New job application received", application_message,
                    app, reverse("received_applications") + f"#application-row-{app.id}"
                )
                _notify_role(
                    "administration", "New job application received", application_message,
                    app, reverse("received_applications") + f"#application-row-{app.id}"
                )
                _notify_candidate_agents(
                    candidate, "Candidate application submitted", application_message,
                    app, reverse("submitted_applications") + f"#application-row-{app.id}"
                )
                _notify_candidate(
                    candidate, "Application submitted successfully",
                    f"Your {app.company.name} application has been submitted successfully.",
                    app, reverse("submitted_applications") + f"#application-row-{app.id}"
                )

                # ------------------------------------------------
                # SEND HR EMAIL
                # ------------------------------------------------

                hr_users = _hr_users_for_company(app.company)
                hr_emails = [u.email.strip() for u in hr_users if (u.email or "").strip()]

                # Backward-compatible fallback for installations that still use
                # a single HR_NOTIFICATION_EMAIL and have no company HR account.
                if not hr_emails:
                    fallback_hr_email = getattr(settings, "HR_NOTIFICATION_EMAIL", "")
                    if fallback_hr_email:
                        hr_emails = [fallback_hr_email.strip()]

                if hr_emails:
                    try:
                        send_mail(
                            f"New {app.company.name} application received",
                            (
                                f"Candidate: {candidate.full_name or 'Candidate'}\n"
                                f"Email: {candidate.email}\n"
                                f"Application ID: {app.id}\n"
                                f"Status: Submitted\n"
                                f"Open Received Applications: {request.build_absolute_uri(reverse('received_applications'))}"
                            ),
                            settings.DEFAULT_FROM_EMAIL,
                            list(dict.fromkeys(hr_emails)),
                            fail_silently=True,
                        )
                    except Exception:
                        pass

                # ------------------------------------------------
                # SHOW SUBMITTED PAGE
                # ------------------------------------------------

                submitted_response = render(
                    request,
                    "core/submitted-application.html",
                    {
                        "candidate_submission": True,
                        "application": app,
                    },
                )
                if is_macro_kiosk_application(app):
                    company_label = app.company.name if app.company else "the company"
                    success_markup = f"""
                    <div id="macro-kiosk-submit-success" style="position:fixed;inset:0;z-index:99999;background:rgba(10,20,35,.72);display:flex;align-items:center;justify-content:center;padding:20px;">
                      <div style="max-width:560px;width:100%;background:#fff;border-radius:16px;padding:38px 28px;text-align:center;box-shadow:0 18px 60px rgba(0,0,0,.25);">
                        <div style="font-size:48px;margin-bottom:12px;">&#10004;&#65039;</div>
                        <h2 style="margin:0 0 12px;color:#173b67;">Successfully Your Application Submitted to {company_label}</h2>
                        <p style="font-size:17px;margin:0 0 8px;">Thanks For Using eDocs 😊</p>
                        <p style="color:#64748b;margin:0;">You will be redirected to Dashboard in <strong><span id="macro-kiosk-submit-countdown">10</span> seconds</strong>...</p>
                      </div>
                    </div>
                    <script>
                    (function () {{
                      var remaining = 10;
                      var counter = document.getElementById("macro-kiosk-submit-countdown");
                      var countdown = window.setInterval(function () {{
                        remaining -= 1;
                        if (counter) counter.textContent = String(remaining);
                        if (remaining <= 0) window.clearInterval(countdown);
                      }}, 1000);
                      window.setTimeout(function () {{
                        window.location.href = {json.dumps(reverse("dashboard"))};
                      }}, 10000);
                    }})();
                    </script>
                    """
                    submitted_response.content = submitted_response.content.replace(
                        b"</body>", success_markup.encode("utf-8") + b"</body>"
                    )
                return submitted_response

            # ====================================================
            # NORMAL SAVE = DRAFT
            # ====================================================

            app.status = "draft"

            app.save(
                update_fields=[
                    "data",
                    "status",
                    "updated_at",
                ]
            )

        # ========================================================
        # SUCCESS
        # ========================================================

        messages.success(
            request,
            "Your information has been saved successfully.",
        )

        target = reverse(
            "candidate_application",
            kwargs={
                "token": invitation.token,
            },
        )

        return redirect(
            f"{target}?section={section}"
        )

    # ============================================================
    # GET
    # ============================================================

    candidate_display_data = saved_data
    if is_macro_kiosk_application(app):
        # The candidate template uses saved_data.<field> for prefill. Persisted
        # MacroKiosk answers are sectioned, so expose a flattened display copy
        # without changing the nested data structure stored in the database.
        candidate_display_data = dict(saved_data)
        for section_name in (
            "macro_section_1", "macro_section_2", "macro_section_3",
            "macro_section_4", "macro_section_5", "macro_section_6",
            "macro_section_7",
        ):
            section_values = saved_data.get(section_name, {})
            if isinstance(section_values, dict):
                candidate_display_data.update(section_values)
        candidate_display_data = _macro_family_field_aliases(candidate_display_data)
        family_rows = []
        persisted_family_rows = saved_data.get("macro_section_1", {}).get("macro_family_rows", []) if isinstance(saved_data.get("macro_section_1", {}), dict) else []
        if isinstance(persisted_family_rows, list):
            family_rows.extend([row for row in persisted_family_rows if isinstance(row, dict) and any(str(v or "").strip() for v in row.values())])
        for family_index in (range(1, 21) if not family_rows else []):
            prefix = f"macro_family_{family_index}_"
            row = {
                "name": candidate_display_data.get(prefix + "name", ""),
                "relationship": candidate_display_data.get(prefix + "relationship", ""),
                "age": candidate_display_data.get(prefix + "age", ""),
                "occupation": candidate_display_data.get(prefix + "occupation", ""),
                "place_of_work": candidate_display_data.get(prefix + "place_of_work", ""),
            }
            if any(str(value or "").strip() for value in row.values()):
                family_rows.append(row)
        # Older applications used one field per relationship. Show those values
        # in the new table without discarding their saved records.
        if not family_rows:
            for relation in ("father", "mother", "spouse", "children", "brothers", "sisters"):
                row = {
                    "name": candidate_display_data.get(relation, ""),
                    "relationship": relation.title() if relation != "brothers" and relation != "sisters" else ("Brother" if relation == "brothers" else "Sister"),
                    "age": candidate_display_data.get(relation + "_age", ""),
                    "occupation": candidate_display_data.get(relation + "_occupation", ""),
                    "place_of_work": candidate_display_data.get(relation + "_place_of_work", candidate_display_data.get(relation + "_work", "")),
                }
                if any(str(value or "").strip() for value in row.values()):
                    family_rows.append(row)
        candidate_display_data["macro_family_rows"] = family_rows
        benefits = (
            candidate_display_data.get("expected_benefits")
            or candidate_display_data.get("expectedbenefits")
            or candidate_display_data.get("expectedsalary")
            or ""
        )
        candidate_display_data["expected_benefits"] = benefits
        candidate_display_data["expectedbenefits"] = benefits
        candidate_display_data["expectedsalary"] = benefits

    tecforte_saved_signature = ""
    if is_tecforte_application(app):
        reusable_tec_signature = CandidateDocument.objects.filter(
            candidate_id=candidate.pk, name="TecForte Applicant Signature"
        ).order_by("-uploaded_at", "-pk").first()
        if reusable_tec_signature:
            try:
                with reusable_tec_signature.file.open("rb") as signature_file:
                    signature_ext = Path(reusable_tec_signature.file.name).suffix.lower().lstrip(".")
                    signature_mime = {"jpg": "jpeg", "jpeg": "jpeg", "webp": "webp"}.get(signature_ext, "png")
                    tecforte_saved_signature = f"data:image/{signature_mime};base64," + base64.b64encode(signature_file.read()).decode("ascii")
            except (OSError, ValueError):
                tecforte_saved_signature = ""

    return render(
        request,
        template,
        {
            "tecforte_saved_signature": tecforte_saved_signature,
            "candidate_application": True,
            "application": app,
            "saved_data": candidate_display_data,
            "uploaded_files": (
                app.files
                .all()
                .order_by("-uploaded_at")
            ),
            "macro_photo": app.files.filter(field_name="macro_doc_1_1").order_by("-uploaded_at").first(),
            "macro_signature": app.files.filter(field_name="macro_doc_5_1").order_by("-uploaded_at").first(),
            "candidate_signature": (
                CandidateDocument.objects.filter(
                    candidate_id=candidate.pk,
                    name="InsiteMY Applicant Signature",
                ).order_by("-uploaded_at", "-pk").first()
                if is_insitemy_application(app) else None
            ),
            "application_id": app.pk,
            "macro_saved_files": [
                {"field": f.field_name, "url": f.file.url, "name": f.file.name}
                for f in app.files.all().order_by("-uploaded_at")
            ],
        },
    )
def _safe_invitation(app):
    try:
        return app.invitation
    except Invitation.DoesNotExist:
        return None


def _latest_audit_event(events, actions, user=None, fallback=False):
    """Return the newest matching event. Events are ordered newest first."""
    fallback_event = None
    for event in events:
        if event.action not in actions:
            continue
        if fallback_event is None:
            fallback_event = event
        if user is not None and event.user_id != user.id:
            continue
        return event
    if user is not None and fallback:
        return fallback_event
    if user is None:
        return fallback_event
    return None

def _shared_hr_access_request(app):
    """Return the effective company-wide HR access decision for an application.

    Older records may contain more than one request. Approved access remains
    effective even if a later legacy row is denied; otherwise the candidate's
    earlier approval could be accidentally hidden from another authorized HR
    account.
    """
    requests = list(app.access_requests.all().order_by("-requested_at"))
    for status in ("approved", "pending", "denied"):
        for access_request in requests:
            if access_request.status == status:
                return access_request
    return None



def _access_request_for(app, role_name, user=None, fallback=False):
    requests = list(app.access_requests.all())
    if user is not None:
        for access_request in requests:
            if access_request.requested_by_id == user.id:
                return access_request
        if not fallback:
            return None
    for access_request in requests:
        if get_role(access_request.requested_by) == role_name:
            return access_request
    return None


def _invite_received_at(app, events):
    invitation = _safe_invitation(app)
    if invitation and (invitation.opened_at or invitation.sent_at):
        return invitation.opened_at or invitation.sent_at
    opened = _latest_audit_event(events, {"invite_viewed"})
    sent = _latest_audit_event(events, {"invite_sent"})
    event = opened or sent
    return event.created_at if event else None


def _audit_step(title, icon, color, date=None, description="", details=None):
    return {
        "title": title,
        "icon": icon,
        "color": color,
        "date": date,
        "description": description,
        "details": details,
    }


def _view_detail_boxes(view_event, download_event, location_label, ip_label, ip_from_view_only=False):
    if ip_from_view_only:
        source = view_event
    elif view_event and (view_event.location or view_event.ip_address):
        source = view_event
    else:
        source = download_event or view_event
    location = source.location if source and source.location else ""
    ip_address = str(source.ip_address) if source and source.ip_address else ""
    return [
        {"label": "Viewed", "date": view_event.created_at if view_event else None, "text": ""},
        {"label": "Downloaded", "date": download_event.created_at if download_event else None, "text": ""},
        {"label": location_label, "date": None, "text": location},
        {"label": ip_label, "date": None, "text": ip_address},
    ]


def _forward_recipient_email(app, event):
    if not event:
        return ""
    prefix = f"Application #{app.id} was forwarded to "
    best_email = ""
    best_gap = None
    for note in app.notification_set.all():
        message = (note.message or "").strip()
        if not message.startswith(prefix):
            continue
        email = message[len(prefix):].strip().rstrip(".")
        gap = abs((note.created_at - event.created_at).total_seconds())
        if best_gap is None or gap < best_gap:
            best_gap = gap
            best_email = email
    return best_email


def _forward_and_hr_access_steps(app, events, user=None, scope_forward=False):
    forward_event = _latest_audit_event(
        events,
        {"forwarded"},
        user if scope_forward else None,
    )
    hr_view = _latest_audit_event(events, {"hr_viewed", "view"})
    hr_download = _latest_audit_event(events, {"hr_downloaded", "download"})
    recipient = _forward_recipient_email(app, forward_event)
    if recipient:
        forward_description = f"The agent forwarded this application to {recipient}."
    else:
        forward_description = "The agent forwarded this application to HR."
    steps = []
    if forward_event:
        steps.append(_audit_step(
            "Forwarding to HR by Agent",
            "bi-share",
            "blue",
            forward_event.created_at,
            forward_description,
        ))
    return steps + [
        _audit_step(
            "Application viewed / downloaded by HR Access",
            "bi-eye",
            "dark",
            details=_view_detail_boxes(
                hr_view,
                hr_download,
                "HR Location",
                "HR IP Address",
            ),
        ),
    ]


def _hr_audit_steps(app, events, user, scoped):
    access_request = _access_request_for(app, "hr", user if scoped else None, fallback=True)
    view_event = _latest_audit_event(
        events, {"hr_viewed", "view"}, user if scoped else None, fallback=True
    )
    download_event = _latest_audit_event(
        events, {"hr_downloaded", "download"}, user if scoped else None, fallback=True
    )
    return [
        _audit_step(
            "Invite Received",
            "bi-envelope-check",
            "blue",
            _invite_received_at(app, events),
            "The invitation was received and the application process was opened.",
        ),
        _audit_step(
            "Application Submitted to HR",
            "bi-file-earmark-check",
            "purple",
            app.submitted_at,
            "Candidate completed and submitted the application to HR.",
        ),
        _audit_step(
            "Access Request Received",
            "bi-person-lock",
            "orange",
            access_request.requested_at if access_request else None,
            "HR requested permission to access the candidate application.",
        ),
        _audit_step(
            "Access Granted",
            "bi-shield-check",
            "green",
            access_request.approved_at if access_request else None,
            "Candidate approved HR access to the application.",
        ),
        _audit_step(
            "Application Viewed / Download",
            "bi-eye",
            "dark",
            details=_view_detail_boxes(
                view_event,
                download_event,
                "HR Location",
                "HR IP Address",
            ),
        ),
    ]


def _agent_audit_steps(app, events, user, scoped):
    access_request = _access_request_for(app, "agent", user if scoped else None, fallback=False)
    view_event = _latest_audit_event(events, {"agent_viewed"}, user if scoped else None)
    download_event = _latest_audit_event(events, {"agent_downloaded"}, user if scoped else None)
    steps = [
        _audit_step(
            "Invite Received",
            "bi-envelope-check",
            "blue",
            _invite_received_at(app, events),
            "The invitation was received and the application process was opened.",
        ),
        _audit_step(
            "Application Submitted to Agent",
            "bi-file-earmark-check",
            "purple",
            app.submitted_at,
            "Candidate completed and submitted the application to the agent.",
        ),
        _audit_step(
            "Request Received",
            "bi-person-lock",
            "orange",
            access_request.requested_at if access_request else None,
            "The agent requested permission to access the candidate application.",
        ),
        _audit_step(
            "Access Granted",
            "bi-shield-check",
            "green",
            access_request.approved_at if access_request else None,
            "Candidate approved agent access to the application.",
        ),
        _audit_step(
            "Application Viewed / Download by Agent",
            "bi-eye",
            "dark",
            details=_view_detail_boxes(
                view_event,
                download_event,
                "Agent Location",
                "Agent IP Address",
            ),
        ),
    ]
    steps.extend(_forward_and_hr_access_steps(app, events, user, scope_forward=scoped))
    return steps


def _candidate_audit_steps(app, events):
    access_requests = list(app.access_requests.all())
    latest_request = access_requests[0] if access_requests else None
    view_event = _latest_audit_event(events, {"view", "hr_viewed"})
    download_event = _latest_audit_event(events, {"download", "hr_downloaded"})
    steps = [
        _audit_step(
            "HR Invite Received / Opened",
            "bi-envelope-check",
            "blue",
            app.created_at,
            "HR invitation was received and the application process was opened.",
        ),
        _audit_step(
            "Application Submitted",
            "bi-file-earmark-check",
            "purple",
            app.submitted_at,
            "Candidate completed and submitted the application.",
        ),
        _audit_step(
            "Access Request Received",
            "bi-person-lock",
            "orange",
            latest_request.requested_at if latest_request else None,
            "HR requested permission to access the candidate application.",
        ),
        _audit_step(
            "Candidate Approved",
            "bi-shield-check",
            "green",
            latest_request.approved_at if latest_request else None,
            "Candidate approved HR access to the application.",
        ),
        # _audit_step(
        #     "Application Viewed / Download",
        #     "bi-eye",
        #     "dark",
        #     details=_view_detail_boxes(
        #         view_event,
        #         download_event,
        #         "HR Location",
        #         "HR IP Address",
        #         ip_from_view_only=True,
        #     ),
        # ),
    ]
    steps.extend(_forward_and_hr_access_steps(app, events))
    return steps


def _audit_modal_steps(app, role, user):
    events = list(app.audit_trails.all())
    if role == "candidate":
        return _candidate_audit_steps(app, events)
    if role == "agent":
        return _agent_audit_steps(app, events, user, scoped=True)
    if role == "hr":
        return _hr_audit_steps(app, events, user, scoped=True)
    invitation = _safe_invitation(app)
    inviter_role = get_role(invitation.invited_by) if invitation and invitation.invited_by_id else None
    if inviter_role == "agent":
        return _agent_audit_steps(app, events, user, scoped=False)
    steps = _hr_audit_steps(app, events, user, scoped=False)
    if any(event.action == "forwarded" for event in events):
        steps.extend(_forward_and_hr_access_steps(app, events))
    return steps


def _prepare_application_audit(app, role, user):
    events = list(app.audit_trails.all())
    app.hr_viewed = any(event.action in {"view", "hr_viewed"} for event in events)
    access_requests = list(app.access_requests.all())
    app.latest_access_request = access_requests[0] if access_requests else None
    app.audit_events = events
    app.latest_view_event = _latest_audit_event(events, {"view", "hr_viewed"})
    app.latest_download_event = _latest_audit_event(events, {"download", "hr_downloaded"})
    if role == "agent":
        # Agent access is shared with the HR access request for an
        # application forwarded by this agent. Once the candidate approves
        # the HR request, the same approval unlocks the forwarded application
        # for the originating agent.
        app.agent_access_request = _access_request_for(
            app, "agent", user, fallback=False
        )
        if app.agent_access_request is None:
            app.agent_access_request = _shared_hr_access_request(app)
    app.audit_steps = _audit_modal_steps(app, role, user)


@login_required(login_url="/login/")
def submitted_applications(request):

    role = get_role(request.user)

    apps = (
        JobApplication.objects
        .filter(
            status__in={
                "submitted",
                "reviewed",
                "shortlisted",
                "rejected",
            }
        )
        .select_related(
            "candidate",
            "company",
            "invitation",
            "invitation__invited_by",
        )
        .prefetch_related(
            "access_requests__requested_by",
            "audit_trails__user",
            "notification_set",
        )
        .order_by("-submitted_at")
    )

    if role == "candidate":

        candidate = candidate_for_user(request.user)

        if candidate:
            apps = apps.filter(candidate=candidate)
        else:
            apps = apps.none()

    elif role == "agent":
        # Submitted Applications for an agent means applications that this
        # agent has explicitly forwarded to HR.
        apps = apps.filter(
            audit_trails__user=request.user,
            audit_trails__action="forward_confirmed",
            archived=False,
        ).distinct()

    elif role == "hr":
        company_name = hr_company_name(request.user)
        apps = apps.filter(company__name__iexact=company_name)

    elif role != "administration":
        return redirect("dashboard")

    # ---------------------------------------------------------
    # CLEAN APPLICANT NAME FOR DISPLAY
    # ---------------------------------------------------------

    for app in apps:

        if not app.candidate:
            app.display_name = "Candidate"
            _prepare_application_audit(app, role, request.user)
            continue

        display_name = ""

        # First preference:
        # saved application personal information
        if isinstance(app.data, dict):

            personal = app.data.get(
                "personal_information",
                {}
            )

            if isinstance(personal, dict):

                display_name = (
                    personal.get("name")
                    or personal.get("full_name")
                    or ""
                )

        # Fallback to Candidate model
        if not display_name:
            display_name = app.candidate.full_name

        # Clean duplicate / legacy values
        display_name = normalize_person_name(display_name)

        if not display_name:
            display_name = "Candidate"

        app.display_name = display_name

        _prepare_application_audit(app, role, request.user)

    response = render(
        request,
        "core/submitted-application.html",
        {
            "applications": apps,
            "role": role,
        },
    )
    if role == "candidate":
        response = _attach_logout_confirmation(
            response, "candidate-submitted-logout-confirmation"
        )
    return response

@role_required("hr", "agent", "administration")
def received_applications(request):
    role = get_role(request.user)

    # The Received Applications page has two states:
    #   /received-applications/            -> active applications
    #   /received-applications/?archived=1 -> archived applications
    # Keep the same database records; only change which archived state is
    # selected for display.
    show_archived = request.GET.get("archived") == "1"

    apps = (
        JobApplication.objects
        .filter(
            status__in={"submitted", "reviewed", "shortlisted", "rejected"},
            archived=show_archived,
        )
        .select_related("candidate", "company", "invitation", "invitation__invited_by")
        .prefetch_related(
            "files",
            "access_requests__requested_by",
            "audit_trails__user",
            "notification_set",
        )
        .order_by("-submitted_at")
    )

    if role == "hr":
        company_name = hr_company_name(request.user)
        apps = apps.filter(company__name__iexact=company_name)
    elif role == "agent":
        # Only show applications that this agent actually invited the candidate
        # to complete. Applications created by another route stay hidden.
        forwarded_ids = AuditTrail.objects.filter(user=request.user, action="forward_confirmed").values("application_id")
        apps = apps.filter(invitation__invited_by=request.user).exclude(pk__in=forwarded_ids)

    for app in apps:
        if app.candidate:
            app.candidate.full_name = normalize_person_name(app.candidate.full_name)

        app.hr_access_request = None
        if role == "agent":
            app.forward_hr_email = _forward_hr_email(app, request.user)
        if role == "hr":
            # Access approval belongs to the application/company team, not to
            # the individual HR login that originally sent the request.
            app.hr_access_request = _shared_hr_access_request(app)

        _prepare_application_audit(app, role, request.user)

    return render(
        request,
        "core/received-application.html",
        {
            "applications": apps,
            "role": role,
            "show_archived": show_archived,
        },
    )


@role_required("hr", "agent", "administration")
def archive_application(request, pk):
    if request.method != "POST":
        return redirect("received_applications")

    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"),
        pk=pk,
        status__in={"submitted", "reviewed", "shortlisted", "rejected"},
    )
    role = get_role(request.user)

    if role == "hr":
        expected = hr_company_name(request.user)
        if not app.company or app.company.name.strip().lower() != expected.lower():
            raise Http404
    elif role == "agent":
        if not AgentClient.objects.filter(agent=request.user, candidate=app.candidate).exists():
            raise Http404

    app.archived = True
    app.archived_at = timezone.now()
    app.save(update_fields=["archived", "archived_at", "updated_at"])
    _audit_event(request, app, "archived")
    messages.success(request, f"Application #{app.id} archived successfully.")
    return redirect("received_applications")


@role_required("hr", "agent", "administration")
def unarchive_application(request, pk):
    if request.method != "POST":
        return redirect(reverse("received_applications") + "?archived=1")

    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"),
        pk=pk,
        archived=True,
    )
    role = get_role(request.user)
    if role == "hr":
        expected = hr_company_name(request.user)
        if not app.company or app.company.name.strip().lower() != expected.lower():
            raise Http404
    elif role == "agent":
        if not AgentClient.objects.filter(agent=request.user, candidate=app.candidate).exists():
            raise Http404

    app.archived = False
    app.archived_at = None
    app.save(update_fields=["archived", "archived_at", "updated_at"])
    _audit_event(request, app, "unarchived")
    messages.success(request, f"Application #{app.id} restored to active applications.")
    return redirect(reverse("received_applications") + "?archived=1")




@role_required("hr", "agent")
def request_application_access(request, pk):
    """Send one approval request per application."""

    role = get_role(request.user)

    if request.method != "POST":
        return redirect(
            "submitted_applications" if role == "agent"
            else "received_applications"
        )

    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"),
        pk=pk,
        status__in={"submitted", "reviewed", "shortlisted", "rejected"},
    )

    if role == "hr":
        expected_company = hr_company_name(request.user)

        if (
            not app.company
            or app.company.name.strip().lower() != expected_company.lower()
        ):
            messages.error(
                request,
                "You can request access only for applications belonging to your assigned company."
            )
            return redirect("received_applications")

    elif not AgentClient.objects.filter(
        agent=request.user,
        candidate=app.candidate,
    ).exists():
        raise Http404

    # One request per application, shared by HR and Agent.
    existing = ApplicationAccessRequest.objects.filter(
        application=app
    ).first()

    if existing:
        if existing.status == "approved":
            messages.success(
                request,
                "Access has already been approved. You can view the application."
            )
        elif existing.status == "pending":
            messages.info(
                request,
                "Access request already sent. Waiting for candidate approval."
            )
        elif existing.status == "denied":
            messages.error(
                request,
                "Access was denied. Duplicate requests are not allowed."
            )
        else:
            messages.info(
                request,
                "An access request already exists for this application."
            )

        return redirect(
            "submitted_applications" if role == "agent"
            else "received_applications"
        )

    if not app.candidate or not app.candidate.email:
        messages.error(
            request,
            "The candidate does not have a valid email address for approval."
        )
        return redirect(
            "submitted_applications" if role == "agent"
            else "received_applications"
        )

    access_request = ApplicationAccessRequest.objects.create(
        application=app,
        candidate=app.candidate,
        requested_by=request.user,
        status="pending",
    )

    request_message = (
        f"{request.user.get_full_name() or request.user.username} requested access "
        f"to Application #{app.id} ({app.company.name if app.company else 'Company'})."
    )

    approval_url = request.build_absolute_uri(
        reverse(
            "application_access_approval",
            kwargs={"token": access_request.token},
        )
    )
    deny_url = f"{approval_url}?decision=deny"

    candidate_name = normalize_person_name(app.candidate.full_name) or "Client"
    company_name = app.company.name if app.company else "Stalwart Business Solutions"

    email_html = render_to_string(
        "core/email-application-access-request.html",
        {
            "approval_url": approval_url,
            "deny_url": deny_url,
            "candidate_name": candidate_name,
            "company_name": company_name,
            "application_id": app.id,
        },
        request=request,
    )

    try:
        send_mail(
            subject="Approval required to share your job application",
            message=(
                f"Dear {candidate_name},\n\n"
                f"{request.user.get_full_name() or request.user.username} from "
                f"Stalwart Business Solutions has requested access to your "
                f"{company_name} job application (Application #{app.id}).\n\n"
                f"Please review and approve the request here:\n{approval_url}\n\n"
                f"If you want to deny the request, use this link:\n{deny_url}\n\n"
                "No application data is shared unless you approve."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[app.candidate.email],
            html_message=email_html,
            fail_silently=False,
        )

        access_request.email_sent_at = timezone.now()
        access_request.save(update_fields=["email_sent_at"])

    except Exception as exc:
        access_request.delete()

        EmailLog.objects.create(
            recipient=app.candidate.email,
            subject="Approval required to share your job application",
            success=False,
            error=str(exc),
        )

        messages.error(
            request,
            "The access request could not be emailed to the client. No request was created."
        )
        return redirect(
            "submitted_applications" if role == "agent"
            else "received_applications"
        )

    EmailLog.objects.create(
        recipient=app.candidate.email,
        subject="Approval required to share your job application",
        success=True,
    )

    _audit_event(request, app, "access_requested")

    _notify_candidate(
        app.candidate, "Application access requested", request_message,
        app, reverse("submitted_applications")
    )
    _notify_candidate_agents(
        app.candidate, "Application access requested", request_message,
        app, reverse("submitted_applications")
    )
    _notify_role(
        "administration", "Application access requested", request_message,
        app, reverse("received_applications")
    )

    messages.success(
        request,
        "Request Access sent to the candidate. An approval link has been emailed."
    )

    return redirect(
        "submitted_applications" if role == "agent"
        else "received_applications"
    )

def _application_access_approved_response(request):
    """Show a brief success confirmation, then send the candidate to login/signup."""
    login_url = reverse("login")
    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="5;url={login_url}">
  <title>Approval Successful</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: grid; place-items: center;
      background: #f5f7fb; font-family: Arial, sans-serif; color: #202938; }}
    .approval-card {{ width: min(90%, 460px); box-sizing: border-box; padding: 38px 30px;
      text-align: center; background: #fff; border-radius: 14px;
      box-shadow: 0 8px 30px rgba(20, 35, 60, .10); }}
    .approval-check {{ width: 58px; height: 58px; margin: 0 auto 18px; border-radius: 50%;
      display: grid; place-items: center; background: #e8f7ee; color: #198754; font-size: 32px; }}
    h1 {{ margin: 0 0 12px; font-size: 25px; }}
    p {{ margin: 8px 0; color: #596579; line-height: 1.5; }}
    #approval-countdown {{ color: #198754; font-weight: 700; }}
  </style>
</head>
<body>
  <main class="approval-card">
    <div class="approval-check" aria-hidden="true">&#10003;</div>
    <h1>Approved Successfully!</h1>
    <p>Your access request has been approved successfully.</p>
    <p>You will be redirected to the Signup / Login page in
      <span id="approval-countdown">5</span> seconds.</p>
  </main>
  <script>
    (function () {{
      var remaining = 5;
      var counter = document.getElementById('approval-countdown');
      var timer = window.setInterval(function () {{
        remaining -= 1;
        counter.textContent = remaining;
        if (remaining <= 0) {{
          window.clearInterval(timer);
          window.location.replace({json.dumps(login_url)});
        }}
      }}, 1000);
    }})();
  </script>
</body>
</html>"""
    return HttpResponse(html)


def application_access_approval(request, token):
    """Let the candidate/client approve or deny an HR access request."""
    access_request = get_object_or_404(
        ApplicationAccessRequest.objects.select_related(
            "application__candidate", "application__company", "requested_by"
        ),
        token=token,
    )
    app = access_request.application
    candidate = access_request.candidate

    if access_request.status == "approved":
        if request.user.is_authenticated:
            auth_logout(request)
        return _application_access_approved_response(request)
    if access_request.status == "denied":
        return render(request, "core/application-access-approval.html", {
            "access_request": access_request, "application": app, "candidate": candidate,
            "already_denied": True,
        })

    if request.method == "GET" and request.GET.get("decision", "").strip().lower() == "deny":
        action = "deny"
    elif request.method == "POST":
        action = request.POST.get("action", "").strip().lower()
    else:
        action = ""

    candidate_name = normalize_person_name(candidate.full_name) or candidate.email

    if action == "approve":
        access_request.status = "approved"
        access_request.approved_at = timezone.now()
        access_request.save(update_fields=["status", "approved_at"])
        _audit_event(request, app, "access_approved")

        approval_message = f"{candidate_name} approved your access request for Application #{app.id}."
        _notify_users(
            _hr_team_users(_hr_team_owner_for_user(access_request.requested_by)),
            "Application access approved", approval_message, app,
            reverse("received_applications"),
        )
        _notify_role("administration", "Application access approved", approval_message, app, reverse("received_applications"))
        _notify_candidate(candidate, "Application access approved", "Your application access request has been approved.", app, reverse("submitted_applications"))
        _notify_candidate_agents(candidate, "Application access approved", approval_message, app, reverse("submitted_applications"))

        candidate_email = (candidate.email or "").strip()
        if candidate_email:
            try:
                send_mail(
                    subject=f"Application access approval confirmation - #{app.id}",
                    message=(f"Thank you, {candidate_name}. You approved access to Application #{app.id} for "
                             f"{access_request.requested_by.get_full_name() or access_request.requested_by.email}."),
                    from_email=settings.DEFAULT_FROM_EMAIL, recipient_list=[candidate_email], fail_silently=False,
                )
                EmailLog.objects.create(recipient=candidate_email, subject=f"Application access approval confirmation - #{app.id}", success=True)
            except Exception as exc:
                EmailLog.objects.create(recipient=candidate_email, subject=f"Application access approval confirmation - #{app.id}", success=False, error=str(exc))

        hr_recipients = [
            (user.email or "").strip()
            for user in _hr_team_users(_hr_team_owner_for_user(access_request.requested_by))
            if user.is_active and (user.email or "").strip()
        ]
        if hr_recipients:
            try:
                send_mail(
                    subject=f"Application access approved - #{app.id}",
                    message=(f"Access to Application #{app.id} has been approved by {candidate_name}.\n\n"
                             f"Open Received Applications: {request.build_absolute_uri(reverse('received_applications'))}"),
                    from_email=settings.DEFAULT_FROM_EMAIL, recipient_list=hr_recipients, fail_silently=False,
                )
                for hr_email in hr_recipients:
                    EmailLog.objects.create(recipient=hr_email, subject=f"Application access approved - #{app.id}", success=True)
            except Exception as exc:
                for hr_email in hr_recipients:
                    EmailLog.objects.create(recipient=hr_email, subject=f"Application access approved - #{app.id}", success=False, error=str(exc))

        # Confirm approval, then automatically redirect to the public login/signup page.
        if request.user.is_authenticated:
            auth_logout(request)
        return _application_access_approved_response(request)

    if action == "deny":
        access_request.status = "denied"
        access_request.denied_at = timezone.now()
        access_request.save(update_fields=["status", "denied_at"])

        denial_message = f"{candidate_name} denied your access request for Application #{app.id}."
        _notify_users(
            _hr_team_users(_hr_team_owner_for_user(access_request.requested_by)),
            "Application access denied", denial_message, app,
            reverse("received_applications"),
        )
        _notify_role("administration", "Application access denied", denial_message, app, reverse("received_applications"))
        _notify_candidate(candidate, "Application access denied", "Your application access request was denied.", app, reverse("submitted_applications"))
        _notify_candidate_agents(candidate, "Application access denied", denial_message, app, reverse("submitted_applications"))

        hr_email = (access_request.requested_by.email or "").strip()
        if hr_email:
            try:
                send_mail(
                    subject=f"Application access denied - #{app.id}",
                    message=(f"Access to Application #{app.id} was denied by {candidate_name}.\n\n"
                             f"Open Received Applications: {request.build_absolute_uri(reverse('received_applications'))}"),
                    from_email=settings.DEFAULT_FROM_EMAIL, recipient_list=[hr_email], fail_silently=False,
                )
                EmailLog.objects.create(recipient=hr_email, subject=f"Application access denied - #{app.id}", success=True)
            except Exception as exc:
                EmailLog.objects.create(recipient=hr_email, subject=f"Application access denied - #{app.id}", success=False, error=str(exc))

        return render(request, "core/application-access-approval.html", {
            "access_request": access_request, "application": app, "candidate": candidate, "denied_now": True,
        })

    return render(request, "core/application-access-approval.html", {
        "access_request": access_request, "application": app, "candidate": candidate,
    })


def _application_pdf_response(app, request=None):
    from .application_pdf import build_application_pdf

    context = _application_display_context(app)
    context.update({
        "application": app,
        "uploaded_files": list(app.files.all().order_by("-uploaded_at")),
        "form_slug": application_form_slug(app),
        "submitted_fields": _dynamic_form_fields(app),
        "field_groups": _dynamic_field_groups(app),
        "files_by_field": _files_by_field(app) if is_nevigate_application(app) else context.get("files_by_field", {}),
        "role": get_role(request.user) if request and request.user.is_authenticated else "candidate",
    })
    return build_application_pdf(app, context)


def _stringify_app_value(value):
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    if value is None:
        return ""
    if isinstance(value, list):
        parts = [_stringify_app_value(item) for item in value]
        return ", ".join(part for part in parts if part)
    if isinstance(value, dict):
        return ""
    text = str(value).strip()
    if text.lower() in {"please select", "select"}:
        return ""
    return text


class SafeDisplayDict(dict):
    """Template-safe mapping: missing keys render as empty, not as an error."""

    def __missing__(self, key):
        return ""


def _flatten_application_data(data):
    flat = SafeDisplayDict()
    if not isinstance(data, dict):
        return flat

    def walk(obj):
        if not isinstance(obj, dict):
            return
        for key, val in obj.items():
            if isinstance(val, dict):
                walk(val)
            else:
                flat[key] = _stringify_app_value(val)

    walk(data)
    return flat


def _section_values(data, name):
    raw = data.get(name) if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return SafeDisplayDict()
    return SafeDisplayDict(
        {
            key: _stringify_app_value(val)
            for key, val in raw.items()
            if not isinstance(val, dict)
        }
    )


def _yes_no_details(answer, details):
    answer = (answer or "").strip()
    details = (details or "").strip()
    if answer.lower() == "yes" and details:
        return f"Yes, {details}"
    return answer


def _macro_driving_licence_display(data):
    """Build the MacroKiosk driving-licence answer with its entered class."""
    section = _section_values(data, "macro_section_4")
    answer = (
        section.get("macro_driving_licence")
        or section.get("macro_4_checkbox_19")
        or section.get("macro_4_checkbox_20")
        or ""
    )
    details = section.get("elaborate_10") or ""
    return _yes_no_details(answer, details)


def _files_by_field(app):
    mapping = SafeDisplayDict()
    for uploaded in app.files.all().order_by("uploaded_at", "id"):
        mapping[uploaded.field_name] = uploaded
    return mapping

def _occupation_label(flat):
    position = flat.get("position_applied") or ""
    others = flat.get("others") or ""
    if position and others and "other" in position.lower():
        return f"{position} ({others})"
    if position:
        return position
    # Backward compatibility for legacy MacroKiosk records saved under the
    # checkbox field names.
    parts = [
        flat.get(f"macro_1_checkbox_{index}")
        for index in range(1, 9)
        if flat.get(f"macro_1_checkbox_{index}")
    ]
    return ", ".join(parts) if parts else others




def _residence_label(flat):
    """Return one MacroKiosk residence choice, even for legacy multi-check records."""
    choices = (
        ("macro_1_checkbox_9", "I live in my own house"),
        ("macro_1_checkbox_10", "With Parents"),
        ("macro_1_checkbox_11", "Rented Home"),
        ("macro_1_checkbox_12", "Others"),
    )

    # Older submissions may contain more than one checked checkbox. Match the
    # candidate form's normalization rule: retain the last option in form order.
    selected = ""
    for key, label in choices:
        value = flat.get(key)
        if isinstance(value, (list, tuple)):
            value = next((item for item in reversed(value) if item), "")
        elif isinstance(value, dict):
            value = next((item for item in reversed(list(value.values())) if item), "")
        if value:
            text = str(value).strip()
            selected = label if text.lower() in {"on", "true", "1", "yes"} else text

    if selected == "Others":
        extra = flat.get("others_2") or ""
        if isinstance(extra, (list, tuple)):
            extra = next((item for item in reversed(extra) if item), "")
        elif isinstance(extra, dict):
            extra = next((item for item in reversed(list(extra.values())) if item), "")
        return f"Others ({str(extra).strip()})" if extra else "Others"
    return selected




def _last_nonempty_part(value):
    text = (value or "").strip()
    if not text:
        return ""
    parts = [part.strip() for part in text.split(",") if part.strip()]
    return parts[-1] if parts else text


def _macro_family_field_aliases(flat):
    """Populate canonical MacroKiosk family fields from legacy field names."""
    if not isinstance(flat, dict):
        return flat
    for relation in ("father", "mother", "spouse", "children", "brothers", "sisters"):
        for suffix, aliases in {
            "age": (f"{relation}_age",),
            "occupation": (f"{relation}_occupation", f"{relation}_job"),
            "place_of_work": (
                f"{relation}_place_of_work", f"{relation}_work",
                f"{relation}_place", f"{relation}_workplace",
                f"{relation}_work_place", f"{relation}_placeofwork",
            ),
        }.items():
            canonical = f"{relation}_{suffix}"
            current = flat.get(canonical)
            if current not in (None, "", [], {}):
                continue
            for alias in aliases:
                candidate = flat.get(alias)
                if candidate not in (None, "", [], {}):
                    flat[canonical] = candidate
                    break
    # Keep every legacy spelling present so Django templates never raise
    # VariableDoesNotExist when an older record uses a different key.
    for relation in ("father", "mother", "spouse", "children", "brothers", "sisters"):
        for suffix, aliases in {
            "age": (f"{relation}_age",),
            "occupation": (f"{relation}_occupation", f"{relation}_job"),
            "place_of_work": (
                f"{relation}_place_of_work", f"{relation}_work",
                f"{relation}_place", f"{relation}_workplace",
                f"{relation}_work_place", f"{relation}_placeofwork",
            ),
        }.items():
            canonical = f"{relation}_{suffix}"
            value = flat.get(canonical, "")
            for alias in aliases:
                if flat.get(alias) in (None, "", [], {}):
                    flat[alias] = value or ""
    return flat


def _application_display_context(app):
    data = app.data if isinstance(app.data, dict) else {}
    fields = _flatten_application_data(data)
    fields = _macro_family_field_aliases(fields)
    macro_family_rows = []
    persisted_family_rows = data.get("macro_section_1", {}).get("macro_family_rows", []) if isinstance(data.get("macro_section_1", {}), dict) else []
    if isinstance(persisted_family_rows, list):
        for saved_row in persisted_family_rows:
            if not isinstance(saved_row, dict):
                continue
            row = {
                "name": saved_row.get("name", saved_row.get("family_name", "")),
                "relationship": saved_row.get("relationship", saved_row.get("relation", "")),
                "age": saved_row.get("age", ""),
                "occupation": saved_row.get("occupation", saved_row.get("job", "")),
                "place_of_work": saved_row.get(
                    "place_of_work", saved_row.get("work", saved_row.get("workplace", saved_row.get("place", "")))
                ),
            }
            if any(str(value or "").strip() for value in row.values()):
                macro_family_rows.append(row)
    for family_index in (range(1, 21) if not macro_family_rows else []):
        prefix = f"macro_family_{family_index}_"
        row = {
            "name": fields.get(prefix + "name", ""),
            "relationship": fields.get(prefix + "relationship", ""),
            "age": fields.get(prefix + "age", ""),
            "occupation": fields.get(prefix + "occupation", ""),
            "place_of_work": fields.get(prefix + "place_of_work", ""),
        }
        if any(str(value or "").strip() for value in row.values()):
            macro_family_rows.append(row)
    if not macro_family_rows:
        for relation in ("father", "mother", "spouse", "children", "brothers", "sisters"):
            row = {
                "name": fields.get(relation, ""),
                "relationship": relation.title() if relation not in {"brothers", "sisters"} else ("Brother" if relation == "brothers" else "Sister"),
                "age": fields.get(relation + "_age", ""),
                "occupation": fields.get(relation + "_occupation", ""),
                "place_of_work": fields.get(relation + "_place_of_work", fields.get(relation + "_work", "")),
            }
            if any(str(value or "").strip() for value in row.values()):
                macro_family_rows.append(row)
    section1 = _section_values(data, "macro_section_1")
    section3 = _section_values(data, "macro_section_3")

    # MacroKiosk reuses the names `others` and `others_2` in Position Applied
    # and Family Information. Keep those values sourced from section 1 only.
    if is_macro_kiosk_application(app):
        fields["others"] = section1.get("others", "")
        fields["others_2"] = section1.get("others_2", "")

    # Language / Dialect must use only its own section-3 fields. Older records
    # may have stored these as scalar `others` / `others_2` values; ignore lists
    # because they contain values from the other sections' duplicate names.
    legacy_lang_other = section3.get("others", "")
    legacy_lang_other_2 = section3.get("others_2", "")
    if isinstance(legacy_lang_other, (list, tuple, dict)):
        legacy_lang_other = ""
    if isinstance(legacy_lang_other_2, (list, tuple, dict)):
        legacy_lang_other_2 = ""
    fields["lang_other"] = section3.get("lang_other") or legacy_lang_other or ""
    fields["lang_other_2"] = section3.get("lang_other_2") or legacy_lang_other_2 or ""

    # The HR/PDF display should show the licence answer and its entered class
    # together, while retaining the original `elaborate_10` value separately.
    if is_macro_kiosk_application(app):
        driving_display = _macro_driving_licence_display(data)
        if driving_display:
            fields["macro_driving_licence"] = driving_display
            fields["macro_4_checkbox_19"] = driving_display
    personal = _section_values(data, "personal_information")
    personal["medical_display"] = _yes_no_details(
        personal.get("medical_condition"),
        personal.get("medical_condition_details"),
    )
    personal["criminal_display"] = _yes_no_details(
        personal.get("criminal_offence"),
        personal.get("criminal_offence_details"),
    )
        
    def _macro_display_value(value):
        """Normalize repeated POST values without printing duplicate identical values."""
        if isinstance(value, (list, tuple)):
            cleaned = []
            for item in value:
                item = _stringify_app_value(item).strip()
                if item and item not in cleaned:
                    cleaned.append(item)
            return ", ".join(cleaned)
        return _stringify_app_value(value).strip()

    def _macro_display_rows(section_name, group_number, field_names):
        section_values = data.get(section_name, {})
        if not isinstance(section_values, dict):
            section_values = {}
        rows = []
        base_row = {name: _macro_display_value(section_values.get(name, "")) for name in field_names}
        if any(base_row.values()):
            rows.append(base_row)
        repeated = {}
        repeat_pattern = re.compile(r"^repeat" + str(group_number) + r"_row(\d+)_(.+)$")
        for saved_key, saved_value in section_values.items():
            match = repeat_pattern.match(str(saved_key))
            if not match:
                continue
            row_number, field_name = int(match.group(1)), match.group(2)
            field_name = re.sub(r"__\d+$", "", field_name)
            if field_name in field_names:
                repeated.setdefault(row_number, {})[field_name] = _macro_display_value(saved_value)
        for row_number in sorted(repeated):
            row = {name: repeated[row_number].get(name, "") for name in field_names}
            if any(row.values()):
                rows.append(row)
        # Remove exact duplicate base/repeat snapshots only; keep distinct entries.
        unique_rows = []
        seen_rows = set()
        for row in rows:
            signature = tuple(_macro_display_value(row.get(name, "")) for name in field_names)
            if signature not in seen_rows:
                seen_rows.add(signature)
                unique_rows.append(row)
        return unique_rows

    macro_employment_rows = _macro_display_rows(
        "macro_section_2", 0,
        ("datefrom", "dateto", "height", "location", "superior", "position", "ssalary", "esalary", "reasons", "macro_2_text_1"),
    )
    # Education's first row uses dedicated names so it cannot collide with
    # Employment History or Continuing Education fields. Keep legacy aliases
    # for applications saved before these dedicated names were introduced.
    education_section = data.get("macro_section_3", {})
    if not isinstance(education_section, dict):
        education_section = {}
    else:
        education_section = dict(education_section)
    if not education_section.get("macro_edu_college"):
        education_section["macro_edu_college"] = education_section.get("height", "")
    if not education_section.get("macro_edu_location"):
        education_section["macro_edu_location"] = education_section.get("location", "")
    for saved_key, saved_value in list(education_section.items()):
        match = re.match(r"^(repeat1_row\d+)_(height|location)(__\d+)?$", str(saved_key))
        if match:
            suffix = "macro_edu_college" if match.group(2) == "height" else "macro_edu_location"
            new_key = f"{match.group(1)}_{suffix}{match.group(3) or ''}"
            education_section.setdefault(new_key, saved_value)
    data_for_education = dict(data)
    data_for_education["macro_section_3"] = education_section
    original_data = data
    data = data_for_education
    macro_education_rows = _macro_display_rows(
        "macro_section_3", 1,
        ("macro_edu_college", "macro_edu_location", "yearfrom", "yearto", "qualification"),
    )
    data = original_data
    macro_continuing_education = {
        name: _section_values(data, "macro_section_3").get(name, "")
        for name in ("height_2", "location_2", "yearfrom_2", "yearto_2", "qualification_2")
    }

    return {
        "fields": fields,
        "macro_family_rows": macro_family_rows,
        "macro_employment_rows": macro_employment_rows,
        "macro_education_rows": macro_education_rows,
        "macro_continuing_education": macro_continuing_education,
        "saved_data": data,
        "pi": personal,
        "iq": _section_values(data, "iq_test"),
        "consent": _section_values(data, "consent"),
        "emp": _section_values(data, "employment_expectations"),
        "ref": _section_values(data, "reference"),
        "decl": _section_values(data, "declaration"),
        "files_by_field": _files_by_field(app),
        "occupation_label": _occupation_label(section1) if is_macro_kiosk_application(app) else _occupation_label(fields),
        "residence_label": _residence_label(section1) if is_macro_kiosk_application(app) else _residence_label(fields),
        

    }



def _valid_forward_access(request, app):
    """Validate a secure HR forwarding session for one application."""
    if get_role(request.user) != "hr":
        return False
    token_value = request.session.get(f"forward_access_{app.pk}", "")
    if not token_value:
        return False
    invite = (
        AccountInvitation.objects
        .select_related("company")
        .filter(
            token=token_value,
            target_role="hr",
            email__iexact=(request.user.email or "").strip(),
        )
        .first()
    )
    if not invite or not invite.company or not app.company:
        return False
    return invite.company_id == app.company_id


def forwarded_application_entry(request, token, pk):
    """Landing page for an application forwarded to a specific HR email."""
    invitation = get_object_or_404(
        AccountInvitation.objects.select_related("company"),
        token=token,
        target_role="hr",
    )
    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company").prefetch_related("files"),
        pk=pk,
    )

    if not invitation.company_id or invitation.company_id != app.company_id:
        raise Http404

    expected_email = (invitation.email or "").strip().lower()

    if not request.user.is_authenticated:
        login_url = f"{reverse('login')}?next={request.build_absolute_uri()}"
        return redirect(login_url)

    if (request.user.email or "").strip().lower() != expected_email:
        messages.error(
            request,
            "Please log in or register with the HR email address that received this application.",
        )
        return redirect("dashboard")

    if get_role(request.user) != "hr":
        messages.error(request, "This forwarded application is available to an HR account only.")
        return redirect("dashboard")

    expected_type = (
        "insitemy" if "insite" in invitation.company.name.lower()
        else "tecforte" if "tecforte" in invitation.company.name.lower()
        else "macro_kiosk"
    )
    if user_application_type(request.user) != expected_type:
        messages.error(
            request,
            f"This application belongs to {invitation.company.name}. "
            "Please use the matching company HR account.",
        )
        return redirect("dashboard")

    request.session[f"forward_access_{app.pk}"] = str(invitation.token)
    request.session.modified = True
    return redirect("application_detail", pk=app.pk)



@role_required("hr", "administration", "agent", "candidate")
def application_detail(request, pk):
    app = get_object_or_404(
        JobApplication.objects
        .select_related("candidate", "company")
        .prefetch_related("files"),
        pk=pk,
    )

    role = get_role(request.user)

    # HR accounts are company-scoped.
    # HR users cannot access applications belonging to other companies.
    if role == "hr":
        expected_company = hr_company_name(request.user)

        if (
            not app.company
            or app.company.name.strip().lower() != expected_company.lower()
        ):
            raise Http404

        # Normal HR access requires approval.
        # A valid, email-bound forwarding link is an exception.
        if not _valid_forward_access(request, app):
            # Any approved request for this application grants access to all
            # HR users in the same company team (three shared logins).
            access_request = (
                ApplicationAccessRequest.objects
                .filter(application=app, status="approved")
                .order_by("-approved_at", "-requested_at")
                .first()
            )

            if not access_request:
                messages.info(
                    request,
                    "Request Access must be approved by the client "
                    "before this application can be viewed.",
                )
                return redirect("received_applications")

    
    
      
    
    # Agent access and approval checks.
    if role == "agent":
        if not AgentClient.objects.filter(
            agent=request.user,
            candidate=app.candidate,
        ).exists():
            raise Http404

        was_forwarded = app.audit_trails.filter(
            user=request.user,
            action="forwarded",
        ).exists()

        # HR can request the candidate's approval after the agent forwards
        # the application. That approval is shared with the originating
        # agent for this forwarded application.
        has_approved_shared_access = app.access_requests.filter(
            status="approved"
        ).exists()

        if was_forwarded and not has_approved_shared_access:
            messages.info(
                request,
                "The candidate must approve access before you can view this "
                "forwarded application.",
            )
            return redirect("submitted_applications")
    # Candidates can access only their own applications.
    if role == "candidate":
        candidate = candidate_for_user(request.user)

        if not candidate or app.candidate_id != candidate.pk:
            raise Http404

    if role not in {"candidate", "agent", "hr", "administration"}:
        raise Http404

    # Record HR and Agent activity only after access checks succeed.
    if role == "hr":
        _record_hr_audit(
            request,
            app,
            (
                "hr_downloaded"
                if request.GET.get("download", "").lower() in {"pdf", "zip", "1"}
                else "hr_viewed"
            ),
        )

    elif role == "agent":
        _record_agent_audit(
            request,
            app,
            (
                "agent_downloaded"
                if request.GET.get("download", "").lower() in {"pdf", "zip", "1"}
                else "agent_viewed"
            ),
        )

    # Normalize the candidate's name for display.
    if app.candidate:
        app.candidate.full_name = normalize_person_name(
            app.candidate.full_name
        )

    if request.GET.get("file"):
        uploaded = get_object_or_404(app.files, pk=request.GET["file"]) if request.GET["file"].isdigit() else None
        if not uploaded:
            raise Http404
        name = Path(uploaded.file.name).name
        content_type = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(Path(name).suffix.lower(), "application/octet-stream")
        try:
            response = FileResponse(uploaded.file.open("rb"), as_attachment=request.GET.get("download") == "1" or content_type == "application/octet-stream", filename=name, content_type=content_type)
        except (OSError, ValueError):
            raise Http404("Uploaded file is not available.")
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, no-store"
        response["Content-Security-Policy"] = "sandbox"
        return response

    if request.GET.get("download", "").lower() == "zip":
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            archive.writestr(f"application_{app.pk}.pdf", _application_pdf_response(app, request).content)
            for uploaded in app.files.all():
                try:
                    with uploaded.file.open("rb") as source:
                        archive.writestr(f"documents/{uploaded.pk}_{Path(uploaded.file.name).name}", source.read())
                except (OSError, ValueError):
                    raise Http404("An uploaded file is missing. Please contact support.")
        response = HttpResponse(buffer.getvalue(), content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="application_{app.pk}_with_documents.zip"'
        response["Cache-Control"] = "private, no-store"
        return response

    # PDF download.
    if request.GET.get("download", "").lower() == "pdf":
        return _application_pdf_response(app, request)

    if is_insitemy_application(app):
        # Office Use Only is maintained by HR/Admin separately from candidate
        # answers. Keep it in its own data namespace so candidate submissions
        # and the PDF-generation data are never overwritten.
        insitemy_office_fields = (
            "company_insite_my_com", "company_insite_my_innovations",
            "company_insite_my_systems", "company_orangefin_asia",
            "iq_it_test_score", "disc_d", "disc_i", "disc_s", "disc_c",
            "interviewer_1", "interviewer_2", "to_hire",
            "position_offered", "salary_offered", "reporting_to_team",
            "basic_salary", "start_date", "salary_others",
            "hiring_manager_interviewer_1_name", "hiring_manager_interviewer_1_date",
            "hiring_manager_interviewer_2_name", "hiring_manager_interviewer_2_date",
            "ceo_coo_signature", "ceo_coo_name", "ceo_coo_date",
            "salary_comparison_current_staff", "hr_suggestion",
            "candidate_bmi", "hr_signature", "hr_name", "hr_date",
            "hr_manager_signature", "hr_manager_name", "hr_manager_date",
        )
        if request.method == "POST" and request.POST.get("save_insitemy_office_use") == "1":
            if role not in {"hr", "administration"}:
                raise Http404
            raw_existing = app.data if isinstance(app.data, dict) else {}
            existing_office_data = raw_existing.get("insitemy_office_use", {})
            office_data = dict(existing_office_data) if isinstance(existing_office_data, dict) else {}
            checkbox_fields = {
                "company_insite_my_com", "company_insite_my_innovations",
                "company_insite_my_systems", "company_orangefin_asia",
            }
            for office_key in insitemy_office_fields:
                if office_key in checkbox_fields:
                    office_data[office_key] = "Yes" if request.POST.get(office_key) == "on" else ""
                else:
                    office_data[office_key] = request.POST.get(office_key, "").strip()
            updated_data = dict(raw_existing)
            updated_data["insitemy_office_use"] = office_data
            app.data = updated_data
            app.save(update_fields=["data"])
            messages.success(request, "InsiteMy Office Use Only details saved.")
            return redirect("application_detail", pk=app.pk)

    if is_macro_kiosk_application(app) and request.method == "POST" and request.POST.get("save_macro_kiosk_office_use") == "1":
        if role != "hr" or not is_macro_kiosk_application(app):
            raise Http404
        macro_office_keys = ('office_additional_comments', 'office_affirmed_by', 'office_age', 'office_appointment_benefits', 'office_appointment_company', 'office_appointment_department', 'office_appointment_designation', 'office_appointment_grade', 'office_appointment_salary', 'office_appointment_start_date', 'office_approved_by', 'office_current_address', 'office_dob', 'office_email', 'office_executive_approval', 'office_family_age_1', 'office_family_age_2', 'office_family_age_3', 'office_family_age_4', 'office_family_age_5', 'office_family_age_6', 'office_family_age_7', 'office_family_name_1', 'office_family_name_2', 'office_family_name_3', 'office_family_name_4', 'office_family_name_5', 'office_family_name_6', 'office_family_name_7', 'office_family_occupation_1', 'office_family_occupation_2', 'office_family_occupation_3', 'office_family_occupation_4', 'office_family_occupation_5', 'office_family_occupation_6', 'office_family_occupation_7', 'office_family_relationship_4', 'office_family_relationship_5', 'office_family_relationship_6', 'office_family_relationship_7', 'office_family_work_1', 'office_family_work_2', 'office_family_work_3', 'office_family_work_4', 'office_family_work_5', 'office_family_work_6', 'office_family_work_7', 'office_first_comments', 'office_first_interviewed_by', 'office_first_result', 'office_full_name', 'office_handphone', 'office_house_phone', 'office_human_capital', 'office_identity_card', 'office_interview_1_rating', 'office_interview_1_remarks', 'office_interview_2_rating', 'office_interview_2_remarks', 'office_interview_3_rating', 'office_interview_3_remarks', 'office_interview_4_rating', 'office_interview_4_remarks', 'office_interview_5_rating', 'office_interview_5_remarks', 'office_interview_6_rating', 'office_interview_6_remarks', 'office_major_shortcomings', 'office_marital_status', 'office_nationality', 'office_office_phone', 'office_permanent_address', 'office_place_of_birth', 'office_reference_comments', 'office_reference_company', 'office_reference_date', 'office_reference_relationship', 'office_reference_spoken_to', 'office_second_comments', 'office_second_interviewed_by', 'office_second_result', 'office_sex', 'office_verbal_police_vetting', 'office_vetting_conducted_by', 'office_vetting_date')
        data = app.data if isinstance(app.data, dict) else {}
        updated = dict(data)
        for office_key in macro_office_keys:
            updated[office_key] = request.POST.get(office_key, "").strip()
        app.data = updated
        app.save(update_fields=["data"])
        messages.success(request, "MacroKiosk Office Use Only details saved.")
        return redirect("application_detail", pk=app.pk)

    if application_form_slug(app) == "tecforte":
        # HR/admin can update the TecForte "For Office Use Only" fields on
        # the received application. Candidate-submitted form data is preserved.
        office_use_fields = (
            "office_use_interviewed_by",
            "office_use_probationary_period",
            "office_use_interview_date",
            "office_use_salary_awarded",
            "office_use_job_grade",
            "office_use_allowance",
            "office_use_job_title",
            "office_use_department_section",
            "office_use_employment_commencement_date",
            "office_use_approved_by_head_of_department",
            "office_use_remarks",
            "office_use_approved_by",
            "office_use_verified_by",
            "office_use_assessed_by",
        )
        if request.method == "POST" and request.POST.get("save_tecforte_office_use") == "1":
            if role not in {"hr", "administration"}:
                raise Http404
            raw_existing = app.data if isinstance(app.data, dict) else {}
            stored_section = raw_existing.get("tecforte_application")
            if not isinstance(stored_section, dict):
                stored_section = dict(raw_existing)
            else:
                stored_section = dict(stored_section)
            for office_key in office_use_fields:
                stored_section[office_key] = request.POST.get(office_key, "").strip()
            updated_data = dict(raw_existing)
            updated_data["tecforte_application"] = stored_section
            app.data = updated_data
            app.save(update_fields=["data"])
            messages.success(request, "TecForte Office Use Only details saved.")
            return redirect("application_detail", pk=app.pk)

        raw_data = app.data if isinstance(app.data, dict) else {}
        tecforte_data = raw_data.get("tecforte_application")
        if not isinstance(tecforte_data, dict):
            # Older submissions were saved at the root before TecForte was
            # assigned its own data section.
            tecforte_data = raw_data
        fields = dict(tecforte_data)

        print("TEC FORTE HEALTH DEBUG")
        print("ROOT:", raw_data.get("health_job_denied"))
        print("NESTED:", tecforte_data.get("health_job_denied"))
        print("DETAILS:", tecforte_data.get("health_job_denied_details"))

        # Translate the form's POST names to the stable keys used by the
        # existing TecForte received-application layout.
        mapping = {
            "position_applied": "position_applied_for",
            "employee_referral": "employee_referral_employee_name_and_work_location",
            "direct_source": "direct_job_portal_newspaper_e_mail_hr_recruiter",
            "third_party_agency": "third_party_agency_name",
            "other_source": "others_please_specify",
            "birthplace": "birthplace_city_state",
            "ic_new": "i_c_no_new", "ic_old": "i_c_no_old",
            "spouse_name": "name_of_spouse", "children_count": "no_of_children",
            "contact_address": "address",
            "home_tel": "permanent_tel_home", "office_tel": "tel_office",
            "mobile_tel": "tel_mobile", "fax_number": "permanent_fax_number",
            "email": "e_mail",
            "permanent_address": "home_address",
            "permanent_home_tel": "tel_home", "permanent_fax": "fax_number",
            "driving_license": "driving_licence_classes_a_b_b1_b2_c_d_e_e1_e2_f_g_h_i",
            "commencement_date": "date_of_commencement",
            "notice_period": "notice_of_termination",
            "applicant_signature": "signature_of_applicant",
            "declaration_date": "declaration_date",
        }
        for display_key, source_key in mapping.items():
            if source_key in tecforte_data:
                fields[display_key] = tecforte_data[source_key]

        fields["date"] = tecforte_data.get("date", "")
        for proficiency_key in ("malay_level", "english_level"):
            if fields.get(proficiency_key):
                fields[proficiency_key] = str(fields[proficiency_key]).strip().title()
        if fields.get("other_language"):
            other_rating = str(tecforte_data.get("tec_language_rating_4", "") or "").strip().title()
            fields["other_language"] = str(fields["other_language"]) + (f" — {other_rating}" if other_rating else "")
        learned_parts = (
            tecforte_data.get("employee_referral_employee_name_and_work_location"),
            tecforte_data.get("direct_job_portal_newspaper_e_mail_hr_recruiter"),
            tecforte_data.get("third_party_agency_name"),
            tecforte_data.get("others_please_specify"),
        )
        fields["how_learned"] = " | ".join(
            str(value).strip() for value in learned_parts if str(value or "").strip()
        )

        # Keep the original compact summary cards populated from the first
        # corresponding row; the complete answer list below displays every row.
        for display_key, source_key in {
            "secondary_school": "tec_name_of_school_1",
            "secondary_period": "tec_period_1",
            "secondary_certificate": "tec_certificates_obtained_1",
            "university_institute": "tec_name_of_institute___computer___software_1",
            "university_period": "tec_period_4",
            "university_qualification": "tec_degree___diploma___certificate_1",
            "malay_level": "tec_language_rating_1",
            "english_level": "tec_language_rating_2",
            "other_language": "tec_language___computer___software_4",
            "english_test_year": "tec_year_1",
            "english_test_exam": "tec_exam_1",
            "english_test_course": "tec_course_title_1",
            "english_test_grade": "tec_grade_received_1",
            "extra_year": "tec_year_4",
            "extra_activities": "tec_activities_1",
            "extra_rank": "tec_rank___position_1",
            "ref1_name": "tec_name_1", "ref1_address": "tec_address_1",
            "ref1_tel": "tec_tel_no_1", "ref2_name": "tec_name_2",
            "ref2_address": "tec_address_2", "ref2_tel": "tec_tel_no_2",
        }.items():
            if source_key in tecforte_data:
                fields[display_key] = tecforte_data[source_key]

        labels = {
            "position_applied_for": "Position Applied For", "date": "Application Date",
            "employee_referral_employee_name_and_work_location": "Employee Referral",
            "direct_job_portal_newspaper_e_mail_hr_recruiter": "Direct Source",
            "third_party_agency_name": "Third Party Agency", "others_please_specify": "Other Source",
            "full_name": "Full Name", "birthdate": "Birthdate", "birthplace_city_state": "Birthplace",
            "age": "Age", "i_c_no_new": "I/C No. (New)", "i_c_no_old": "I/C No. (Old)",
            "race": "Race", "marital_status": "Marital Status", "name_of_spouse": "Name of Spouse",
            "no_of_children": "No. of Children", "epf_no": "EPF No.", "socso_no": "SOCSO No.",
            "income_tax_no": "Income Tax No.", "address": "Contact Address",
            "permanent_tel_home": "Contact Home Telephone", "tel_office": "Office Telephone",
            "tel_mobile": "Mobile Telephone", "permanent_fax_number": "Contact Fax",
            "e_mail": "Email", "home_address": "Permanent Address", "tel_home": "Permanent Home Telephone",
            "fax_number": "Permanent Fax", "driving_licence_classes_a_b_b1_b2_c_d_e_e1_e2_f_g_h_i": "Driving Licence Classes",
            "expected_salary": "Expected Salary", "date_of_commencement": "Date of Commencement",
            "notice_of_termination": "Notice of Termination", "signature_of_applicant": "Applicant Signature",
            "declaration_date": "Declaration Date",
            "health_job_denied": "Job on Health Grounds", "health_job_denied_details": "Job on Health Grounds - Details & Date",
            "health_heart": "Heart Conditions / Blood Pressure", "health_heart_details": "Heart Conditions - Details & Date",
            "health_migraine": "Migraine / Persistent Headaches", "health_migraine_details": "Migraine - Details & Date",
            "health_eye": "Eye Conditions", "health_eye_details": "Eye Conditions - Details & Date",
            "health_ear": "Ear Conditions", "health_ear_details": "Ear Conditions - Details & Date",
            "health_alcohol_drug": "Alcohol / Drug Problems", "health_alcohol_drug_details": "Alcohol / Drug Problems - Details & Date",
            "health_mental_stress": "Mental Illness / Stress Related Problems", "health_mental_stress_details": "Mental / Stress Problems - Details & Date",
            "health_specialist_operation": "Specialist / Operations", "health_specialist_operation_details": "Specialist / Operations - Details & Date",
            "health_hospital": "Hospitalisation", "health_hospital_details": "Hospitalisation - Details & Date",
            "health_treatment": "Current Medical Treatment", "health_treatment_details": "Current Treatment - Details & Date",
            "health_medication": "Regular Medication", "health_medication_details": "Regular Medication - Details & Date",
            "health_covid_vaccine": "2 Covid-19 Vaccine Dosages", "health_covid_vaccine_date": "Covid-19 Vaccine Date",
            "health_other_issues": "Other Health Issues", "health_other_issues_details": "Other Health Issues - Details & Date",
            "health_pregnant": "Pregnancy", "health_pregnant_months": "Pregnancy - Months",
            "health_medical_leave_last_year": "Medical Leave - Last Year (Days)", "health_medical_leave_year_before": "Medical Leave - Year Before Last Year (Days)",
            "health_declaration_full_name": "Health Declaration Full Name", "health_declaration_signature": "Health Declaration Signature", "health_declaration_date": "Health Declaration Date",
        }
        # Include every saved answer (including all repeated table rows and
        # technical skill fields), not only the first row represented by the
        # legacy summary cards.
        tecforte_all_fields = []
        for key, value in tecforte_data.items():
            if key in {"documents", "saved_sections", "completed_sections"} or key.startswith("_"):
                continue
            if isinstance(value, dict) or value in (None, "", []):
                continue
            if isinstance(value, list):
                value = ", ".join(str(item) for item in value if str(item).strip())
            else:
                value = str(value).strip()
            if not value:
                continue
            label = labels.get(key, key.replace("___", " / ").replace("_", " ").strip().title())
            tecforte_all_fields.append({"label": label, "value": value})

        return render(request, "core/TecForte_Application.html", {
            "application": app, "role": role, "fields": fields,
            "saved_data": raw_data, "tecforte_all_fields": tecforte_all_fields,
            "uploaded_files": app.files.all().order_by("-uploaded_at"),
            "occupation_label": fields.get("position_applied", ""),
        })
    if application_form_slug(app) in {"raddish", "nevigate"}:
        slug = application_form_slug(app)
        template = "core/raddish_application.html" if slug == "raddish" else "core/Nevigate-application.html"
        app_data = app.data if isinstance(app.data, dict) else {}
        saved_section = app_data.get(f"{slug}_application", {})
        if not isinstance(saved_section, dict):
            saved_section = {}

        nevigate_table_rows = {}
        if slug == "nevigate":
            saved_labels = saved_section.get("_field_labels", {})
            if not isinstance(saved_labels, dict):
                saved_labels = {}

            def _nevigate_rows(section_terms, column_terms, key_prefixes=(), direct_fields=None):
                records = {}
                for saved_key, raw_value in saved_section.items():
                    if str(saved_key).startswith("_") or raw_value in (None, "", [], {}):
                        continue
                    label_text = str(saved_labels.get(saved_key) or saved_key.replace("_", " "))
                    key_base = re.sub(r"^repeat\d+_row\d+_", "", str(saved_key), flags=re.I)
                    key_base = re.sub(r"__\d+$", "", key_base)
                    key_norm = re.sub(r"[^a-z0-9]+", " ", key_base.casefold()).strip()
                    combined = re.sub(r"[^a-z0-9]+", " ", f"{label_text} {saved_key}".casefold()).strip()
                    belongs = any(term in combined for term in section_terms) or any(
                        key_base.casefold().startswith(prefix.casefold()) for prefix in key_prefixes
                    )
                    if not belongs:
                        continue
                    # Prefer the field's own label, but use its stable key as a fallback.
                    label_only = label_text.split(" - ", 1)[-1]
                    label_norm = re.sub(r"[^a-z0-9]+", " ", label_only.casefold()).strip()
                    direct_fields = direct_fields or {}
                    column = direct_fields.get(key_base.casefold())
                    if not column:
                        column = next((name for name, terms in column_terms.items()
                                       if any(term in label_norm for term in terms)), None)
                    if not column:
                        column = next((name for name, terms in column_terms.items()
                                       if any(term in key_norm for term in terms)), None)
                    if not column:
                        continue
                    repeat_match = re.search(r"(repeat\d+)_row(\d+)_", str(saved_key), re.I)
                    row_key = (repeat_match.group(1).lower(), int(repeat_match.group(2))) if repeat_match else ("base", 0)
                    value = _stringify_app_value(raw_value)
                    if column in {"from", "to"}:
                        date_match = re.fullmatch(r"(\d{4})-(\d{2})-\d{2}", value)
                        if date_match:
                            value = f"{date_match.group(2)}/{date_match.group(1)}"
                    if value and not records.setdefault(row_key, {}).get(column):
                        records[row_key][column] = value
                return [
                    record for _, record in sorted(
                        records.items(), key=lambda item: (0 if item[0][0] == "base" else 1, item[0][1])
                    ) if any(record.values())
                ]

            nevigate_table_rows = {
                "education": _nevigate_rows(
                    ("education",),
                    {"from": ("month year from", "date from"), "to": ("month year to", "date to"),
                     "institution": ("school college university attended", "institution attended"),
                     "qualification": ("highest qualification",), "course": ("course studied",)}
                ),
                "technical": _nevigate_rows(
                    ("technical professional qualification", "technical qualification"),
                    {"from": ("month year from", "date from", "technical month year from"), "to": ("month year to", "date to", "technical month year to"),
                     "title": ("title of course", "course title"), "college": ("college attended",),
                     "year": ("year of qualification",)}, ("technical_",),
                    {"technical_month_year_from": "from", "technical_month_year_to": "to",
                     "technical_course_title": "title", "technical_college_attended": "college",
                     "technical_year_of_qualification": "year"}
                ),
                "membership": _nevigate_rows(
                    ("membership of professional bodies", "membership"),
                    {"particulars": ("particulars", "name of society", "membership particulars"), "from": ("month year from", "date from", "membership month year from"),
                     "to": ("month year to", "date to", "membership month year to"), "position": ("position held",)}, ("membership_",),
                    {"membership_particulars": "particulars", "membership_month_year_from": "from",
                     "membership_month_year_to": "to", "membership_position_held": "position"}
                ),
                "awards": _nevigate_rows(
                    ("awards",),
                    {"year": ("year",), "description": ("title description basis for the awards", "title description basis for awards"),
                     "organization": ("organization country", "organization")}
                ),
                "employment": _nevigate_rows(
                    ("employment record", "employment history", "employment"),
                    {"from": ("date from", "month year from"), "to": ("date to", "month year to"),
                     "company": ("company name principal activities", "company name"),
                     "address": ("address",), "leaving": ("designation leaving", "leaving designation"),
                     "joining": ("designation",), "starting": ("starting salary",),
                     "last": ("last drawn salary",), "reason": ("reasons for leaving", "reason for leaving")}, ("employment_",),
                    {"employment_date_from": "from", "employment_date_to": "to", "employment_company": "company",
                     "employment_address": "address", "employment_designation_joining": "joining",
                     "employment_designation_leaving": "leaving", "employment_starting_salary": "starting",
                     "employment_last_drawn_salary": "last", "employment_reason_leaving": "reason"}
                ),
            }
            # Separate joining and leaving designation labels where both contain the word "designation".
            for record in nevigate_table_rows.get("employment", []):
                if record.get("leaving") and record.get("joining") == record.get("leaving"):
                    record["leaving"] = ""
            # Prefer relation-specific field keys. Legacy duplicate field names are
            # still supported below for previously saved applications.
            family_order = ["spouse", "father", "mother", "children", "siblings"]
            family_values = {relation: {"name": "", "age": "", "occupation": "", "contact": ""}
                             for relation in family_order}
            explicit_family_found = False
            for relation in family_order:
                for field_name in ("name", "age", "occupation", "contact"):
                    value = _stringify_app_value(saved_section.get(f"{relation}_{field_name}", ""))
                    if value:
                        family_values[relation][field_name] = value
                        explicit_family_found = True
            if not explicit_family_found:
                repeated_family = {"age": [], "occupation": [], "contact": []}
                for saved_key, raw_value in saved_section.items():
                    if str(saved_key).startswith("_") or raw_value in (None, "", [], {}):
                        continue
                    label_text = str(saved_labels.get(saved_key) or saved_key.replace("_", " "))
                    label_only = label_text.split(" - ", 1)[-1]
                    label_norm = re.sub(r"[^a-z0-9]+", " ", label_only.casefold()).strip()
                    value = _stringify_app_value(raw_value)
                    if not value:
                        continue
                    relation = next((r for r in family_order if label_norm == r or
                                     (r == "children" and label_norm in {"child", "children", "childrens"}) or
                                     (r == "siblings" and label_norm in {"siblings", "brothers", "sisters", "brother", "sister"})), None)
                    if relation:
                        family_values[relation]["name"] = value
                    elif label_norm == "age": repeated_family["age"].append(value)
                    elif "occupation" in label_norm: repeated_family["occupation"].append(value)
                    elif "contact number" in label_norm or label_norm in {"contact", "phone number"}:
                        repeated_family["contact"].append(value)
                for idx, relation in enumerate(family_order):
                    for field_name in ("age", "occupation", "contact"):
                        vals = repeated_family[field_name]
                        if idx < len(vals): family_values[relation][field_name] = vals[idx]
            nevigate_family_rows = []
            for relation in family_order:
                rec = dict(family_values[relation])
                rec["relation"] = relation.title()
                if any(rec.get(k) for k in ("name", "age", "occupation", "contact")):
                    nevigate_family_rows.append(rec)

            def _nevigate_ref_value(ref_no, field, aliases, label_terms=()):
                for alias in aliases:
                    for saved_key, raw in saved_section.items():
                        normalized_key = re.sub(r"__\d+$", "", str(saved_key), flags=re.I).casefold()
                        if normalized_key == alias.casefold():
                            value = _stringify_app_value(raw)
                            if value:
                                return value
                # Legacy / generated field keys: resolve by referee number and
                # the label meaning, so the first referee's acquaintance years
                # cannot be lost behind a generic duplicate key.
                for saved_key, raw in saved_section.items():
                    if str(saved_key).startswith("_"):
                        continue
                    label_text = str(saved_labels.get(saved_key) or "")
                    combined = re.sub(r"[^a-z0-9]+", " ", f"{saved_key} {label_text}".casefold()).strip()
                    if not re.search(rf"(?:ref(?:eree|erence)?\s*{ref_no}\b|ref{ref_no}\b)", combined):
                        continue
                    if label_terms and not any(term in combined for term in label_terms):
                        continue
                    value = _stringify_app_value(raw)
                    if field == "years" and value.casefold() in {"yes", "no", "true", "false", "on", "off"}:
                        continue
                    if value:
                        return value
                return ""

            nevigate_reference_rows = []
            for ref_no in (1, 2):
                record = {
                    "name": _nevigate_ref_value(ref_no, "name", (f"ref{ref_no}name",), ("name",)),
                    "occupation": _nevigate_ref_value(ref_no, "occupation", (f"ref{ref_no}pos", f"ref{ref_no}occupation"), ("occupation", "position")),
                    "company": _nevigate_ref_value(ref_no, "company", (f"ref{ref_no}com", f"ref{ref_no}company"), ("company",)),
                    "email": _nevigate_ref_value(ref_no, "email", (f"ref{ref_no}email",), ("email",)),
                    "phone": _nevigate_ref_value(ref_no, "phone", (f"ref{ref_no}phn", f"ref{ref_no}phone"), ("phone", "contact")),
                    "years": _nevigate_ref_value(ref_no, "years", (f"ref{ref_no}years", f"ref{ref_no}acquaintance"), ("years of acquaintance", "no of years", "years acquainted", "period of acquaintance", "years known")),
                }
                if any(_stringify_app_value(value) for value in record.values()):
                    nevigate_reference_rows.append(record)
            def _nevigate_education_answer(exact_key):
                raw = saved_section.get(exact_key, "")
                if isinstance(raw, (list, tuple)):
                    raw = next((item for item in reversed(raw) if str(item).strip()), "")
                return _stringify_app_value(raw)

            # Read only the four Nevigate form controls. Do not search labels
            # across the whole application, which can pull unrelated/old values.
            nevigate_current_education_details = _nevigate_education_answer("currently_pursuing_details")
            nevigate_future_education_reasons = _nevigate_education_answer("intend_to_pursue_reasons")
            nevigate_notice = {"notice": "", "commencement": ""}
            for saved_key, raw_value in saved_section.items():
                if str(saved_key).startswith("_") or raw_value in (None, "", [], {}):
                    continue
                label_text = str(saved_labels.get(saved_key) or "")
                label_norm = re.sub(r"[^a-z0-9]+", " ", label_text.casefold()).strip()
                value = _stringify_app_value(raw_value)
                if "resignation notice period" in label_norm and not nevigate_notice["notice"]:
                    nevigate_notice["notice"] = value
                elif "earliest commencement date" in label_norm and not nevigate_notice["commencement"]:
                    nevigate_notice["commencement"] = value
            _software_raw = saved_section.get("software_experience", "")
            if isinstance(_software_raw, list):
                _software_raw = next((item for item in reversed(_software_raw) if str(item).strip()), "")
            nevigate_software_experience = _stringify_app_value(_software_raw)
            nevigate_computer_skills = []
            skill_names = [("word", "Microsoft Word"), ("excel", "Microsoft Excel"), ("power_point", "Microsoft Power Point"), ("access", "Microsoft Access"), ("email_internet", "Email / Internet")]
            for skill_key, skill_label in skill_names:
                levels = {}
                for level in ("good", "moderate", "poor"):
                    raw = saved_section.get(f"computer_skill_{skill_key}_{level}", "")
                    if isinstance(raw, (list, tuple, set)):
                        raw = next((item for item in reversed(list(raw)) if str(item).strip()), "")
                    if isinstance(raw, bool):
                        levels[level] = raw
                    else:
                        levels[level] = str(raw).strip().casefold() in {"true", "1", "yes", "on", "checked", "✓"}
                nevigate_computer_skills.append({"name": skill_label, **levels})
        else:
            nevigate_reference_rows = []
            nevigate_family_rows = []
            nevigate_software_experience = ""
            nevigate_current_education_details = ""
            nevigate_future_education_reasons = ""
            nevigate_computer_skills = []
            nevigate_notice = {"notice": "", "commencement": ""}

        raddish_photo = None
        raddish_signature = None
        nevigate_photo = None
        nevigate_signature = None
        nevigate_pdpa_signature = None
        if slug == "raddish":
            raddish_labels = saved_section.get("_field_labels", {}) if isinstance(saved_section.get("_field_labels", {}), dict) else {}
            for uploaded in app.files.all().order_by("-uploaded_at", "-id"):
                field_key = re.sub(r"[^a-z0-9]", "", str(uploaded.field_name or "").casefold())
                field_label = re.sub(r"[^a-z0-9]", "", str(raddish_labels.get(uploaded.field_name, "")).casefold())
                filename = re.sub(r"[^a-z0-9]", "", Path(uploaded.file.name).name.casefold())
                is_image = Path(uploaded.file.name).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                if not raddish_signature and any(token in field_key or token in field_label for token in ("applicantsignature", "signatureofapplicant", "declarationsignature")):
                    raddish_signature = uploaded
                if not raddish_photo and is_image and not any(token in field_key or token in field_label or token in filename for token in ("signature", "signatory", "pdpa")):
                    if any(token in field_key or token in field_label or token in filename for token in ("passportphoto", "passportsizephoto", "candidatephoto", "passportphotograph")):
                        raddish_photo = uploaded
                if raddish_photo and raddish_signature:
                    break
        elif slug == "nevigate":
            for uploaded in app.files.all().order_by("-uploaded_at", "-id"):
                field_key = re.sub(r"[^a-z0-9]", "", str(uploaded.field_name or "").casefold())
                if field_key == "nevigatepassportsizephoto" and not nevigate_photo:
                    nevigate_photo = uploaded
                elif field_key == "applicantsignature" and not nevigate_signature:
                    nevigate_signature = uploaded
                elif field_key == "pdpasignature" and not nevigate_pdpa_signature:
                    nevigate_pdpa_signature = uploaded
        return render(request, template, {
            "application": app,
            "role": role,
            "form_title": f"{app.company.name} Employment Application",
            "position": _occupation_label(_flatten_application_data(app_data)),
            "form_saved_data": saved_section,
            "files_by_field": _files_by_field(app) if slug in {"raddish", "nevigate"} else {},
            "photo_file": raddish_photo if slug == "raddish" else nevigate_photo,
            "signature_file": raddish_signature if slug == "raddish" else nevigate_signature,
            "pdpa_signature_file": nevigate_pdpa_signature if slug == "nevigate" else None,
            "field_groups": _dynamic_field_groups(app),
            "uploaded_files": app.files.all().order_by("uploaded_at"),
            "nevigate_table_rows": nevigate_table_rows if slug == "nevigate" else {},
            "nevigate_reference_rows": nevigate_reference_rows if slug == "nevigate" else [],
            "nevigate_family_rows": nevigate_family_rows if slug == "nevigate" else [],
            "nevigate_software_experience": nevigate_software_experience if slug == "nevigate" else "",
            "nevigate_computer_skills": nevigate_computer_skills if slug == "nevigate" else [],
            "nevigate_current_education_details": nevigate_current_education_details if slug == "nevigate" else "",
            "nevigate_future_education_reasons": nevigate_future_education_reasons if slug == "nevigate" else "",
            "nevigate_notice": nevigate_notice if slug == "nevigate" else {"notice": "", "commencement": ""},
        })

    # Select the application template based on company name.
    company_name = (
        (app.company.name or "").strip().lower()
        if app.company
        else ""
    )

    if is_insitemy_application(app):
        template = "core/insitemy-application.html"

    elif is_macro_kiosk_application(app):
        template = "core/macrokiosk-application.html"

    else:
        raise Http404(
            "Application company template not found: "
            f"{app.company.name if app.company else 'No company assigned'}"
        )

    
    
    raw_data = app.data if isinstance(app.data, dict) else {}

    if "raddish" in company_name:
        form_saved_data = raw_data.get("raddish_application", {})
        if not isinstance(form_saved_data, dict):
            form_saved_data = {}
        saved_data = raw_data
    else:
        saved_data = raw_data
        form_saved_data = {}

    # Declaration details expected by the InsiteMy template
    decl = saved_data.get("declaration", {})
    if not isinstance(decl, dict):
       decl = {}
    
    # Support the field name expected by the existing template
    decl.setdefault(
        "appname",
        decl.get("declaration_appname", saved_data.get("consent", {}).get("appname", ""))
    )
    
    
    fields = {}
    
    # Flatten nested MacroKiosk sections, if present.
    for section_name, section_data in saved_data.items():
        if section_name.startswith("macro_section_") and isinstance(section_data, dict):
           fields.update(section_data)
    
    # Also support applications saved directly as flat dictionaries.
    fields.update({
    
        key: value
        for key, value in saved_data.items()
        if not key.startswith("macro_section_")
    })
    
    language_rows = []

    if is_macro_kiosk_application(app):
        # Language / Dialect answers belong to MacroKiosk section 3.
        # Do not read the flattened `fields` first: other MacroKiosk sections
        # reuse names such as "others", and root-level legacy keys can be stale.
        macro_language_section = saved_data.get("macro_section_3", {})
        if not isinstance(macro_language_section, dict):
            macro_language_section = {}

        def _language_items(value):
            """Return every non-empty submitted value without replacing its text."""
            if value is None:
                return []
            if isinstance(value, dict):
                source_items = list(value.values())
            elif isinstance(value, (list, tuple, set)):
                source_items = list(value)
            else:
                raw = str(value).strip()
                if not raw:
                    return []
                if raw.startswith("[") and raw.endswith("]"):
                    try:
                        parsed = ast.literal_eval(raw)
                    except (ValueError, SyntaxError):
                        parsed = None
                    if isinstance(parsed, (dict, list, tuple, set)):
                        return _language_items(parsed)
                return [raw]

            result = []
            for item in source_items:
                result.extend(_language_items(item))
            return result

        def _language_value(key):
            # Section 3 is authoritative. Root-level values are only a
            # compatibility fallback for older applications saved flat.
            value = macro_language_section.get(key)
            if value in (None, ""):
                value = saved_data.get(key, fields.get(key, ""))
            if isinstance(value, (list, tuple)):
                return ", ".join(str(item).strip() for item in value if str(item or "").strip())
            if isinstance(value, dict):
                return ", ".join(str(item).strip() for item in value.values() if str(item or "").strip())
            return str(value).strip() if value is not None else ""

        fixed_languages = (
            ("English", "lang", "lang_2", "lang_3"),
            ("Malay", "lang_4", "lang_5", "lang_6"),
            ("Chinese", "lang_7", "lang_8", "lang_9"),
            ("Tamil", "lang_10", "lang_11", "lang_12"),
        )

        for language_name, speak_key, read_key, write_key in fixed_languages:
            speak = _language_value(speak_key)
            read = _language_value(read_key)
            write = _language_value(write_key)
            # Keep standard rows visible, but display the actual submitted
            # values (never substitute a hard-coded proficiency such as Fair).
            if speak or read or write:
                language_rows.append({
                    "name": language_name,
                    "speak": speak,
                    "read": read,
                    "write": write,
                })

        # Current Language / Dialect custom names have dedicated field names.
        # Do not read `others` / `others_2` lists here: those names are also
        # used by Position Applied and Family Information in MacroKiosk.
        custom_names = []
        for name_key in ("lang_other", "lang_other_2"):
            raw_name = macro_language_section.get(name_key)
            for custom_name in _language_items(raw_name):
                if custom_name.casefold() not in {name.casefold() for name in custom_names}:
                    custom_names.append(custom_name)

        # Backward compatibility for old records that stored a single scalar
        # language name under `others` / `others_2` in section 3.
        if not custom_names:
            for name_key in ("others", "others_2"):
                raw_name = macro_language_section.get(name_key)
                if isinstance(raw_name, (list, tuple, dict)):
                    continue
                for custom_name in _language_items(raw_name):
                    if custom_name.casefold() not in {name.casefold() for name in custom_names}:
                        custom_names.append(custom_name)

        # Existing MacroKiosk form provides two custom proficiency triplets.
        custom_slots = (
            ("lang_13", "lang_14", "lang_15"),
            ("lang_16", "lang_17", "lang_18"),
        )
        for index, (speak_key, read_key, write_key) in enumerate(custom_slots):
            speak = _language_value(speak_key)
            read = _language_value(read_key)
            write = _language_value(write_key)
            name = custom_names[index] if index < len(custom_names) else ""
            if name or speak or read or write:
                language_rows.append({
                    "name": name or "Others",
                    "speak": speak,
                    "read": read,
                    "write": write,
                })

        # If the candidate entered additional names beyond the two proficiency
        # rows, still show each exact name rather than dropping it.
        for name in custom_names[len(custom_slots):]:
            language_rows.append({
                "name": name,
                "speak": "",
                "read": "",
                "write": "",
            })

        # Preserve the submitted custom names for any other template uses.
        fields["lang_other"] = custom_names[0] if custom_names else ""
        fields["lang_other_2"] = custom_names[1] if len(custom_names) > 1 else ""

    # Map common template fields to existing saved values.
    fields.setdefault("date", fields.get("macro_5_date") or fields.get("macro_7_date") or fields.get("dateapplied", ""))
    
    # Provide personal information expected by the InsiteMy template.
    pi = saved_data.get("personal_information", {})
    
    if not isinstance(pi, dict):
       pi = {}
    
    # Support legacy applications where personal information is stored flat.
    for key in (
        "name", "passportnumber", "nationality", "dob", "age",
        "gender","race", "marital_status", "residential_address",
        "residential_city", "residential_state", "residential_country",
        "residential_pincode", "permanent_address", "permanent_city",
        "permanent_state", "permanent_country", "permanent_pincode",
        "height", "weight", "bmi", "email", "phone",
    ):
        if not pi.get(key):
            pi[key] = fields.get(key, "")
    
    pi["medical_display"] = _yes_no_details(
        pi.get("medical_condition"),
        pi.get("medical_condition_details"),
    )
    pi["criminal_display"] = _yes_no_details(
        pi.get("criminal_offence"),
        pi.get("criminal_offence_details"),
    )
    
    # MacroKiosk: restore section-1 values after flattening, because section 3
    # can contain the same legacy keys (`others` / `others_2`).
    macro_family_section = _section_values(saved_data, "macro_section_1")
    if is_macro_kiosk_application(app):
        for key in ("others", "others_2"):
            fields[key] = macro_family_section.get(key, "")
        fields = _macro_family_field_aliases(fields)

        driving_display = _macro_driving_licence_display(saved_data)
        if driving_display:
            fields["macro_driving_licence"] = driving_display
            fields["macro_4_checkbox_19"] = driving_display

    # Prevent missing legacy checkbox fields from breaking application details.
    for number in range(1, 21):
        fields.setdefault(f"macro_4_checkbox_{number}", "")
        # MacroKiosk only: support both Expected Benefits template keys.
        # Older saved applications store this value under "expectedsalary".
    if is_macro_kiosk_application(app):
       expected_benefits = (
          fields.get("expected_benefits")
          or fields.get("expectedbenefits")
          or fields.get("expectedsalary")
          or ""
        )
       fields.setdefault("expected_benefits", expected_benefits)
       fields.setdefault("expectedbenefits", expected_benefits)
       if not fields.get("expectedsalary") and expected_benefits:
           fields["expectedsalary"] = expected_benefits

    # MacroKiosk family field compatibility
    if is_macro_kiosk_application(app):
        for relation in (
            "father", "mother", "spouse",
            "children", "brothers", "sisters"
        ):
            for suffix in ("age", "occupation", "place_of_work"):
                key = f"{relation}_{suffix}"
                fields.setdefault(
                    key,
                    fields.get(
                        f"{relation}_{'work' if suffix == 'place_of_work' else suffix}",
                        ""
                    )
                )
    
    # MacroKiosk only: derive Position Applied and residence labels from
    # section 1, not the flattened mapping where section 3 may overwrite them.
    occupation_label = _occupation_label(macro_family_section) if is_macro_kiosk_application(app) else ""
    residence_label = _residence_label(macro_family_section) if is_macro_kiosk_application(app) else ""
    
    
    
    response = render(
        request,
        template,
        {
            "application": app,
            "role": role,
            "saved_data": saved_data,
            "form_saved_data": form_saved_data,
            "fields": fields,
            "language_rows": language_rows if is_macro_kiosk_application(app) else [],
            "macro_family_rows": _application_display_context(app).get("macro_family_rows", []) if is_macro_kiosk_application(app) else [],
            "macro_employment_rows": _application_display_context(app).get("macro_employment_rows", []) if is_macro_kiosk_application(app) else [],
            "macro_education_rows": _application_display_context(app).get("macro_education_rows", []) if is_macro_kiosk_application(app) else [],
            "can_edit_macro_office": role == "hr" and is_macro_kiosk_application(app),
            "can_edit_insitemy_office": role in {"hr", "administration"} and is_insitemy_application(app),
            "insitemy_office_data": (
                saved_data.get("insitemy_office_use", {})
                if isinstance(saved_data.get("insitemy_office_use", {}), dict) else {}
            ),
            "occupation_label": occupation_label,
            "residence_label": residence_label,
            "pi": pi,
            "decl": decl,
            "iq": saved_data.get("iq_test", {}),
            "emp": saved_data.get("employment_expectations", {}),
            "ref": saved_data.get("reference", {}),
            "consent": saved_data.get("consent", {}),
            
"uploaded_files": (
    app.files.all().order_by("-uploaded_at").exclude(
        field_name__in=("macro_doc_1_1", "macro_doc_5_1")
    ) if is_macro_kiosk_application(app) else app.files.all().order_by("-uploaded_at")
),
"files_by_field": _files_by_field(app) if (is_macro_kiosk_application(app) or is_insitemy_application(app)) else {},
"macro_photo": (
    app.files.filter(field_name="macro_doc_1_1").order_by("-uploaded_at").first()
    if is_macro_kiosk_application(app) else None
),
"macro_signature": (
    app.files.filter(field_name="macro_doc_5_1").order_by("-uploaded_at").first()
    if is_macro_kiosk_application(app) else None
),

        },
    )
    if role == "candidate" and is_macro_kiosk_application(app):
        response = _attach_logout_confirmation(
            response, "macro-candidate-application-logout"
        )
    return response




@role_required("hr")
def forward_macro_consent_email(request, pk):
    """Email only the MacroKiosk Personal Data Consent form to a requested address."""
    if request.method != "POST":
        return redirect("application_detail", pk=pk)

    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"), pk=pk
    )
    if not is_macro_kiosk_application(app):
        raise Http404
    if not app.company or app.company.name.strip().casefold() != hr_company_name(request.user).casefold():
        raise Http404

    recipient = (request.POST.get("recipient_email") or "").strip().lower()
    try:
        from django.core.validators import validate_email
        validate_email(recipient)
    except ValidationError:
        messages.error(request, "Please enter a valid recipient email address.")
        return redirect("application_detail", pk=app.pk)

    data = app.data if isinstance(app.data, dict) else {}
    consent = data.get("macro_section_5", {})
    if not isinstance(consent, dict):
        consent = {}
    candidate_name = normalize_person_name(
        consent.get("macro_5_name") or consent.get("macro_5_yourname")
        or data.get("name") or app.candidate.full_name
    ) or "Candidate"
    candidate_nric = str(
        consent.get("macro_5_nric") or consent.get("nric")
        or (data.get("macro_section_1", {}).get("passportnumber", "")
            if isinstance(data.get("macro_section_1"), dict) else "")
    ).strip()
    consent_date = str(consent.get("macro_5_date") or consent.get("date") or "").strip()
    subject = "AUTHORISATION FOR CORPORATE BACKGROUND CHECK"
    body = (
        "MACROKIOSK Personal Data Consent for Job Applicants\n\n"
        f"I, {candidate_name}, NRIC/Passport No. {candidate_nric or 'Not provided'}, (\"Candidate\"), hereby grant informed consent to Macro Kiosk Berhad (\"Data Controller\") and the appointed screening business partner, VENOVOX SDN BHD (operating in Malaysia, Singapore, and the UK) (\"Data Processor\"), to conduct background screening as part of the recruitment selection/HR policy requirement in assessing my suitability for selection on the position applied or continuance of my employment.\n\n"
        "AUTHORISATION FOR CORPORATE BACKGROUND CHECK\n\n"
        "I have read the Personal Data Protection Notice of the Data Controller and the Data Processor. I explicitly consent to the collection, use and processing of all my personal data and sensitive personal data according to the Personal Data Protection Notice of the Data Controller and the Data Processor. I hereby authorise the Data Controller to release to the Data Processor any and all my personal data, and information concerning my employment or application to seek verification on certain functions to agencies and legal entities. I give my consent to the Data Controller and Data Processor to conduct credit checks on me.\n\n"
        "I explicitly authorise the relevant agencies and legal entities to disclose to the Data Controller, Data Processor and their respective agents all information about or concerning me, including but not limited to the Data Processor’s affiliate companies, my previous or present employers, educational institutions, referees, regulatory and governmental authorities, third-party service providers / verification partners / private and public sector repositories of information / credit bureaus and any other person, organisation or agency possessing relevant information about me within their knowledge or record, and I agree that all such parties shall be released from and held harmless against any liability arising from the disclosure or release of any information that is within their knowledge or records.\n\n"
        "CONSENT TO SCREENING\n\n"
        "I understand that an investigative report may be generated on me. I agree that the Data Controller and the Data Processor and their respective employees and agents shall be released from and held harmless against any liability arising from the processing and the use of any personal data received from such parties in making an employment decision regarding me. I understand that the Data Controller may rely on this authorisation to order additional background reports, including investigative consumer reports, during my employment without asking me further for my authorisation as allowed by law.\n\n"
        "I further acknowledge that any verification, screening or investigative report conducted by the Data Processor is based on information provided by me and/or obtained from third parties. I agree that the Data Processor and its employees and agents shall be released from and held harmless against any liability arising from the results of such screening or report and acknowledge that the reliability, accuracy and completeness of any report depend on the veracity and completeness of the information provided by me. I agree that a copy of this form shall be treated as valid and enforceable as the original. I certify that all the personal information I provided is true and correct. I understand that misrepresentation or omission will constitute sufficient ground for rejection or for subsequent dismissal if I am hired.\n\n"
        "ACKNOWLEDGEMENT AND RELEASE\n\n"
        "I hereby provide my consent to the processing of my personal data according to the Personal Data Protection Notice of the Data Controller and the Data Processor, as well as in the manner as may be further described in this Consent Form, freely, voluntarily, and on an informed basis.\n\n"
        f"Candidate's consent date: {consent_date or 'Not provided'}\n"
        "This email was forwarded from the MacroKiosk application portal."
    )
    try:
        email = EmailMessage(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient],
            cc=[request.user.email] if request.user.email else [],
        )
        signature = app.files.filter(field_name="macro_doc_5_1").order_by("-uploaded_at").first()
        if signature and signature.file:
            try:
                with signature.file.open("rb") as source:
                    content = source.read()
                email.attach(Path(signature.file.name).name, content)
            except (OSError, ValueError):
                pass
        else:
            legacy_signature = str(consent.get("macro_background_signature") or "").strip()
            legacy_match = re.fullmatch(r"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)", legacy_signature, re.I)
            if legacy_match:
                try:
                    content = base64.b64decode(re.sub(r"\s+", "", legacy_match.group(2)), validate=True)
                    ext = "jpg" if legacy_match.group(1).lower() == "jpeg" else legacy_match.group(1).lower()
                    email.attach(f"macro_personal_data_consent_signature.{ext}", content)
                except (ValueError, TypeError):
                    pass
        sent_count = email.send(fail_silently=False)
        if sent_count != 1:
            raise RuntimeError("The email backend did not accept the consent email.")
        EmailLog.objects.create(recipient=recipient, subject=subject, success=True)
        messages.success(request, f"Personal Data Consent emailed to {recipient}. A copy was sent to your email.")
    except Exception as exc:
        EmailLog.objects.create(recipient=recipient, subject=subject, success=False, error=str(exc))
        messages.error(request, "The consent email could not be sent. Please check the email settings and try again.")
    return redirect("application_detail", pk=app.pk)



@role_required("agent")
def forward_application_to_hr(request, pk):
    if request.method != "POST":
        return redirect("submitted_applications")

    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"),
        pk=pk,
        status__in={"submitted", "reviewed", "shortlisted", "rejected"},
        archived=False,
    )

    if not AgentClient.objects.filter(
        agent=request.user,
        candidate=app.candidate,
    ).exists():
        raise Http404

    recipient_email = (request.POST.get("recipient_email") or "").strip().lower()
    if not recipient_email:
        messages.error(request, "Please enter the HR email address to forward this application.")
        return redirect(request.POST.get("next") or "received_applications")

    from django.core.validators import validate_email
    try:
        validate_email(recipient_email)
    except ValidationError:
        messages.error(request, "Please enter a valid HR email address.")
        return redirect(request.POST.get("next") or "received_applications")

    # A forwarding invitation is tied to the exact company and recipient email.
    forward_invite = AccountInvitation.objects.create(
        email=recipient_email,
        invited_by=request.user,
        target_role="hr",
        company=app.company,
    )

    entry_url = request.build_absolute_uri(
        reverse(
            "forwarded_application_entry",
            kwargs={"token": forward_invite.token, "pk": app.pk},
        )
    )
    login_url = request.build_absolute_uri(
        reverse("login") + "?next=" + entry_url
    )
    signup_url = request.build_absolute_uri(
        reverse("signup")
        + "?account_invite="
        + str(forward_invite.token)
        + "&next="
        + entry_url
    )

    candidate_name = normalize_person_name(app.candidate.full_name) or "Candidate"
    subject = f"{app.company.name} - Candidate Application Forwarded"
    body = (
        f"Dear HR Team,\n\n"
        f"{request.user.get_full_name() or request.user.email} has forwarded "
        f"the application of {candidate_name} (Application #{app.id}) to you.\n\n"
        f"If you already have an HR account, log in using the invited email address:\n{login_url}\n\n"
        f"If you do not have an account, register using the invited email address:\n{signup_url}\n\n"
        "After login or registration, the application will open automatically.\n\n"
        "Stalwart Business Solutions"
    )

    try:
        sent = send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [recipient_email],
            fail_silently=False,
        )
        if sent != 1:
            raise RuntimeError("The email backend did not accept the forwarded application.")
        forward_invite.sent_at = timezone.now()
        forward_invite.save(update_fields=["sent_at"])
        EmailLog.objects.create(
            recipient=recipient_email,
            subject=subject,
            success=True,
        )
        Notification.objects.create(
            recipient=request.user,
            application=app,
            title="Application forwarded",
            message=f"Application #{app.id} was forwarded to {recipient_email}.",
            target_url=reverse("submitted_applications"),
        )
        _audit_event(request, app, "forwarded")
        _audit_event(request, app, "forward_confirmed")
        messages.success(request, f"This application is shared to HR ({recipient_email}).")
    except Exception as exc:
        forward_invite.active = False
        forward_invite.save(update_fields=["active"])
        EmailLog.objects.create(
            recipient=recipient_email,
            subject=subject,
            success=False,
            error=str(exc),
        )
        messages.error(request, "The application could not be forwarded. Check the EmailLog for the SMTP error.")

    return redirect(request.POST.get("next") or "received_applications")

@role_required("hr", "administration", "agent", "candidate")
def delete_application_file(request, pk, file_id):
    if request.method != "POST":
        return redirect("application_detail", pk=pk)
    app = get_object_or_404(JobApplication.objects.select_related("candidate", "company"), pk=pk)
    role = get_role(request.user)
    if role == "hr":
        expected = hr_company_name(request.user)
        if not app.company or app.company.name.strip().casefold() != expected.casefold():
            raise Http404
    elif role == "agent":
        if not AgentClient.objects.filter(agent=request.user, candidate=app.candidate).exists():
            raise Http404
    elif role == "candidate":
        candidate = candidate_for_user(request.user)
        if not candidate or app.candidate_id != candidate.pk:
            raise Http404
    uploaded = get_object_or_404(ApplicationFile, pk=file_id, application=app)
    try:
        uploaded.file.delete(save=False)
    except (OSError, ValueError):
        pass
    uploaded.delete()
    _audit_event(request, app, "file_deleted") if any(c[0] == "file_deleted" for c in AuditTrail.ACTION_CHOICES) else None
    messages.success(request, "Application file removed.")
    return redirect("application_detail", pk=pk)

@role_required("hr", "administration", "agent", "candidate")
def application_audit_trail(request, pk):
    app = get_object_or_404(
        JobApplication.objects.select_related("candidate", "company"),
        pk=pk,
    )
    role = get_role(request.user)
    if role == "hr":
        expected = hr_company_name(request.user)
        if not app.company or app.company.name.strip().lower() != expected.lower():
            raise Http404
    elif role == "agent":
        if not AgentClient.objects.filter(agent=request.user, candidate=app.candidate).exists():
            raise Http404
    elif role == "candidate":
        candidate = candidate_for_user(request.user)
        if not candidate or app.candidate_id != candidate.pk:
            raise Http404

    events = list(
        app.audit_trails.select_related("user").order_by("created_at")
    )
    access_requests = list(
        app.access_requests.select_related("requested_by").order_by("requested_at")
    )
    return render(request, "core/application-audit-trail.html", {
        "application": app,
        "events": events,
        "access_requests": access_requests,
        "role": role,
    })


@role_required("hr", "administration")
def update_application_status(request, pk):
    """Allow HR/Admin to move an application through its review lifecycle."""
    if request.method != "POST":
        return redirect("application_detail", pk=pk)

    app = get_object_or_404(JobApplication.objects.select_related("company"), pk=pk)
    if get_role(request.user) == "hr":
        expected_company = hr_company_name(request.user)
        if not app.company or app.company.name.strip().lower() != expected_company.lower():
            raise Http404

    status = request.POST.get("status", "").strip().lower()

    allowed_statuses = {
        "submitted",
        "reviewed",
        "shortlisted",
        "rejected",
    }

    if status not in allowed_statuses:
        messages.error(request, "Invalid application status.")
        return redirect("application_detail", pk=pk)

    app.status = status
    app.save(update_fields=["status", "updated_at"])

    status_message = f"Application #{app.id} status changed to {app.get_status_display()}."
    _notify_candidate(app.candidate, "Application status updated", status_message, app, reverse("submitted_applications"))
    _notify_candidate_agents(app.candidate, "Application status updated", status_message, app, reverse("submitted_applications"))
    if get_role(request.user) == "hr":
        _notify_users(
            _hr_team_users(_hr_team_owner_for_user(request.user)),
            "Application status updated", status_message, app,
            reverse("received_applications"),
        )
    _notify_role("administration", "Application status updated", status_message, app, reverse("received_applications"))

    messages.success(
        request,
        f"Application status updated to {app.get_status_display()}.",
    )
    return redirect("application_detail", pk=pk)


@role_required("hr", "administration")
def delete_application(request, pk):

    if request.method == "POST":

        app = get_object_or_404(
            JobApplication.objects.select_related("company"),
            pk=pk,
        )

        if get_role(request.user) == "hr":
            expected_company = hr_company_name(request.user)
            if not app.company or app.company.name.strip().lower() != expected_company.lower():
                raise Http404

        app.delete()

        messages.success(
            request,
            "Application deleted successfully.",
        )

    return redirect(
        "received_applications"
    )


@role_required("hr", "administration", "agent")
def candidate_list(request):
    candidates = candidate_queryset_for_user(request.user).select_related("user").order_by("-id")
    return render(request, "core/candidate_list.html", {"candidates": candidates, "role": get_role(request.user)})


@role_required("hr", "administration")
def add_candidate(request):
    if request.method == "POST":
        full_name = request.POST.get("full_name", "").strip()
        email = request.POST.get("email", "").strip().lower()
        phone = request.POST.get("phone", "").strip()
        if not full_name or not email:
            messages.error(request, "Name and email are required.")
            return render(request, "core/candidate_add.html")
        candidate, created = Candidate.objects.get_or_create(email=email, defaults={"full_name": full_name, "phone": phone})
        if not created:
            candidate.full_name = full_name; candidate.phone = phone; candidate.save()
        Subscription.objects.get_or_create(candidate=candidate)
        messages.success(request, "Candidate saved successfully.")
        return redirect("candidate_list")
    return render(request, "core/candidate_add.html")


@role_required("hr", "administration", "agent")
def candidate_detail(request, pk):
    candidate = get_object_or_404(Candidate, pk=pk)
    role = get_role(request.user)
    if role == "agent" and not AgentClient.objects.filter(agent=request.user, candidate=candidate).exists():
        raise Http404

    applications = candidate.applications.select_related("company").order_by("-created_at")
    if role == "hr":
        company_name = hr_company_name(request.user)
        applications = applications.filter(company__name__iexact=company_name)

    return render(
        request,
        "core/candidate-detail.html",
        {"candidate": candidate, "role": role, "visible_applications": applications},
    )


@role_required("hr", "administration")
def delete_candidate(request, pk):
    if request.method == "POST":
        get_object_or_404(Candidate, pk=pk).delete()
        messages.success(request, "Candidate deleted successfully.")
    return redirect("candidate_list")


@login_required(login_url="/login/")
def settings_view(request):
    """Administrative settings: company details, users, assignments and legal content."""

    # ================================================================
    # POST
    # ================================================================
    if request.method == "POST":

        action = request.POST.get("action", "").strip()

        if action in {"macro_add_hr_user", "hr_add_team_user"}:
            if get_role(request.user) != "hr":
                messages.error(request, "This action is available only to HR users.")
                return redirect("settings")
            team_owner = _hr_team_owner_for_user(request.user)
            if not team_owner:
                messages.error(request, "HR team account could not be identified.")
                return redirect("settings")
            name = request.POST.get("name", "").strip()
            email = request.POST.get("email", "").strip().lower()
            password = request.POST.get("password", "")
            confirm = request.POST.get("confirm_password", "")
            if not name or not email or not password or not confirm:
                messages.error(request, "Please complete all Add User fields.")
            else:
                try:
                    validate_email(email)
                except ValidationError:
                    messages.error(request, "Enter a valid email address.")
                    return redirect("settings")
                if len(password) < 8:
                    messages.error(request, "Password must contain at least 8 characters.")
                elif password != confirm:
                    messages.error(request, "Passwords do not match.")
                elif User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
                    messages.error(request, "That email address is already registered.")
                else:
                    with transaction.atomic():
                        # Lock the primary profile so concurrent requests cannot exceed two seats.
                        owner_profile, _ = UserProfile.objects.get_or_create(user=team_owner)
                        owner_profile = UserProfile.objects.select_for_update().get(pk=owner_profile.pk)
                        team = _macro_kiosk_team_users(team_owner)
                        if len(team) >= 3:
                            messages.error(request, "All 3 HR accounts are now active. Additional user registration is closed.")
                        else:
                            company_name = (owner_profile.company_name or "").strip() or hr_company_name(team_owner)
                            application_type = application_type_for_company_name(company_name) or owner_profile.application_type or user_application_type(team_owner) or "macro_kiosk"
                            owner_profile.company_name = company_name
                            owner_profile.application_type = application_type
                            owner_profile.save(update_fields=["company_name", "application_type", "updated_at"])
                            new_user = User.objects.create_user(username=email, email=email, password=password, first_name=name, is_active=True)
                            group, _ = Group.objects.get_or_create(name="hr")
                            new_user.groups.add(group)
                            UserProfile.objects.create(
                                user=new_user,
                                company_name=company_name,
                                application_type=application_type,
                                profile_data={HR_TEAM_OWNER_KEY: str(team_owner.pk)},
                            )
                            messages.success(request, f"{name} was added to your {company_name} HR team.")
            return redirect("settings")

        admin_actions = {
            "company", "create_user", "delete_user", "delete_company",
            "assign_agent", "remove_assignment", "update_terms", "update_privacy",
        }
        if action in admin_actions and get_role(request.user) != "administration":
            messages.error(request, "Administrator access is required for this action.")
            return redirect("settings")

        # ============================================================
        # CURRENT USER ACCOUNT SETTINGS
        # Available to every authenticated role.
        # ============================================================
        if action == "account":
            first_name = request.POST.get("first_name", "").strip()
            last_name = request.POST.get("last_name", "").strip()
            email = request.POST.get("email", "").strip().lower()

            if not first_name:
                messages.error(request, "First name is required.")
            elif not email:
                messages.error(request, "Email address is required.")
            elif User.objects.exclude(pk=request.user.pk).filter(email__iexact=email).exists():
                messages.error(request, "That email address is already in use.")
            else:
                request.user.first_name = first_name
                request.user.last_name = last_name
                request.user.email = email
                request.user.username = email
                request.user.save(update_fields=["first_name", "last_name", "email", "username"])
                messages.success(request, "Account settings updated successfully.")
            return redirect("settings")

        # ============================================================
        # COMPANY
        # ============================================================
        if action == "company":

            company_name = request.POST.get(
                "company_name",
                ""
            ).strip()

            company_email = request.POST.get(
                "company_email",
                ""
            ).strip()

            company_phone = request.POST.get(
                "company_phone",
                ""
            ).strip()

            if not company_name:

                messages.error(
                    request,
                    "Company name is required."
                )

            elif Company.objects.filter(
                name__iexact=company_name
            ).exists():

                messages.error(
                    request,
                    f"Company '{company_name}' already exists."
                )

            else:

                Company.objects.create(
                    name=company_name,
                    email=company_email,
                    phone=company_phone,
                )

                messages.success(
                    request,
                    f"{company_name} created successfully."
                )

        # ============================================================
        # CREATE USER
        # ============================================================
        elif action == "create_user":

            name = request.POST.get(
                "name",
                ""
            ).strip()

            email = request.POST.get(
                "email",
                ""
            ).strip().lower()

            password = request.POST.get(
                "newpass",
                ""
            )

            confirm_password = request.POST.get(
                "confirmnewpass",
                ""
            )

            role = request.POST.get(
                "role",
                "candidate"
            ).strip().lower()

            allowed_roles = {
                "candidate",
                "agent",
                "hr",
                "administration",
            }

            if role not in allowed_roles:

                messages.error(
                    request,
                    "Please select a valid role."
                )

            elif not name:

                messages.error(
                    request,
                    "Name is required."
                )

            elif not email:

                messages.error(
                    request,
                    "Email address is required."
                )

            elif len(password) < 8:

                messages.error(
                    request,
                    "Password must contain at least 8 characters."
                )

            elif password != confirm_password:

                messages.error(
                    request,
                    "Passwords do not match."
                )

            elif User.objects.filter(
                email__iexact=email
            ).exists():

                messages.error(
                    request,
                    "A user with this email already exists."
                )

            elif User.objects.filter(
                username__iexact=email
            ).exists():

                messages.error(
                    request,
                    "A user with this username already exists."
                )

            elif role == "hr" and not request.POST.get("company", "").strip():

                messages.error(
                    request,
                    "Please select the company for the HR account."
                )

            else:

                with transaction.atomic():

                    user = User.objects.create_user(
                        username=email,
                        email=email,
                        password=password,
                        first_name=name,
                    )

                    # Administration users are staff
                    if role == "administration":

                        user.is_staff = True

                        user.save(
                            update_fields=[
                                "is_staff"
                            ]
                        )

                    # Remove old role groups if any
                    user.groups.clear()

                    group, _ = Group.objects.get_or_create(
                        name=role
                    )

                    user.groups.add(group)

                    profile, _ = UserProfile.objects.get_or_create(user=user)

                    if role == "hr":
                        company_id = request.POST.get("company", "").strip()
                        selected_company = Company.objects.filter(
                            pk=company_id,
                            is_active=True,
                        ).first()

                        if not selected_company:
                            raise ValidationError(
                                "Invalid company selected for HR account."
                            )

                        profile.application_type = (
                            "insitemy"
                            if selected_company.name.strip().lower() == "insitemy"
                            else "macro_kiosk"
                        )
                        profile.save(
                            update_fields=[
                                "application_type",
                                "updated_at",
                            ]
                        )

                    # Candidate profile
                    if role == "candidate":

                        candidate, _ = Candidate.objects.get_or_create(
                            user=user,
                            defaults={
                                "full_name": name,
                                "email": email,
                            },
                        )

                        # If candidate already exists, keep details updated
                        if (
                            candidate.full_name != name
                            or candidate.email != email
                        ):

                            candidate.full_name = name
                            candidate.email = email

                            candidate.save(
                                update_fields=[
                                    "full_name",
                                    "email",
                                ]
                            )

                        Subscription.objects.get_or_create(
                            candidate=candidate
                        )

                messages.success(
                    request,
                    f"{name} was created successfully as {role.title()}."
                )

        # ============================================================
        # DELETE USER
        # ============================================================
        elif action == "delete_user":

            user_id = request.POST.get(
                "user_id"
            )

            try:

                user = User.objects.get(
                    pk=user_id
                )

                if user.pk == request.user.pk:
                    messages.error(request, "You cannot delete your own logged-in account.")
                elif get_role(user) == "administration":
                    active_admins = [
                        admin for admin in User.objects.filter(is_active=True)
                        if get_role(admin) == "administration"
                    ]
                    if len(active_admins) <= 1:
                        messages.error(request, "The last administrator account cannot be deleted.")
                    else:
                        user.delete()
                        messages.success(request, "User deleted successfully.")
                else:
                    user.delete()
                    messages.success(request, "User deleted successfully.")

            except User.DoesNotExist:

                messages.error(
                    request,
                    "User not found."
                )

        # ============================================================
        # DELETE COMPANY
        # ============================================================
        elif action == "delete_company":

            company_id = request.POST.get(
                "company_id"
            )

            try:

                company = Company.objects.get(
                    pk=company_id
                )

                if JobApplication.objects.filter(
                    company=company
                ).exists():

                    messages.error(
                        request,
                        f"Company '{company.name}' cannot be deleted because it has existing job applications."
                    )

                else:

                    company.delete()

                    messages.success(
                        request,
                        f"Company '{company.name}' deleted successfully."
                    )

            except Company.DoesNotExist:

                messages.error(
                    request,
                    "Company not found."
                )

        # ============================================================
        # ASSIGN AGENT TO CANDIDATE
        # ============================================================
        elif action == "assign_agent":

            agent_id = request.POST.get(
                "agent_id"
            )

            # Support both single and multiple candidate fields
            candidate_id = request.POST.get(
                "candidate_id"
            )

            candidate_ids = request.POST.getlist(
                "candidate_ids[]"
            )

            if not candidate_ids and candidate_id:
                candidate_ids = [candidate_id]

            if not agent_id:

                messages.error(
                    request,
                    "Please select an agent."
                )

            elif not candidate_ids:

                messages.error(
                    request,
                    "Please select at least one candidate."
                )

            else:

                try:

                    agent = User.objects.get(
                        pk=agent_id
                    )

                    if get_role(agent) != "agent":

                        raise ValueError(
                            "Selected user is not an agent."
                        )

                    valid_count = 0

                    for selected_candidate_id in candidate_ids:

                        try:

                            candidate = Candidate.objects.get(
                                pk=selected_candidate_id
                            )

                            AgentClient.objects.get_or_create(
                                agent=agent,
                                candidate=candidate,
                            )

                            valid_count += 1

                        except Candidate.DoesNotExist:

                            continue

                    if valid_count:

                        messages.success(
                            request,
                            f"{valid_count} candidate(s) assigned successfully."
                        )

                    else:

                        messages.error(
                            request,
                            "No valid candidates were selected."
                        )

                except User.DoesNotExist:

                    messages.error(
                        request,
                        "Selected agent was not found."
                    )

                except ValueError:

                    messages.error(
                        request,
                        "Please select a valid agent."
                    )

        # ============================================================
        # REMOVE ASSIGNMENT
        # ============================================================
        elif action == "remove_assignment":

            assignment_id = request.POST.get(
                "assignment_id"
            )

            deleted, _ = AgentClient.objects.filter(
                pk=assignment_id
            ).delete()

            if deleted:

                messages.success(
                    request,
                    "Agent assignment removed successfully."
                )

            else:

                messages.error(
                    request,
                    "Assignment not found."
                )

        # ============================================================
        # TERMS
        # ============================================================
        elif action == "update_terms":

            terms_content = request.POST.get(
                "terms_content",
                ""
            ).strip()

            AppSetting.objects.update_or_create(
                key="terms_content",
                defaults={
                    "value": terms_content
                },
            )

            messages.success(
                request,
                "Terms and Conditions updated successfully."
            )

        # ============================================================
        # PRIVACY
        # ============================================================
        elif action == "update_privacy":

            privacy_content = request.POST.get(
                "privacy_content",
                ""
            ).strip()

            AppSetting.objects.update_or_create(
                key="privacy_content",
                defaults={
                    "value": privacy_content
                },
            )

            messages.success(
                request,
                "Privacy Policy updated successfully."
            )

        # ============================================================
        # INVALID ACTION
        # ============================================================
        else:

            messages.error(
                request,
                "Invalid settings action."
            )

        # ============================================================
        # AFTER POST
        # ============================================================
        return redirect("settings")

    # ================================================================
    # LOAD APP SETTINGS
    # ================================================================
    settings_map = {
        item.key: item.value
        for item in AppSetting.objects.filter(
            key__in=[
                "company_name",
                "company_email",
                "company_phone",
                "terms_content",
                "privacy_content",
            ]
        )
    }

    # ================================================================
    # LOAD COMPANIES
    # ================================================================
    companies = Company.objects.all().order_by("-id")

    # ================================================================
    # LOAD USERS
    # ================================================================
    users = (
        User.objects
        .prefetch_related("groups")
        .all()
        .order_by("-date_joined")
    )

    # ================================================================
    # LOAD AGENTS
    # ================================================================
    agents = [
        user
        for user in users
        if get_role(user) == "agent"
    ]

    # ================================================================
    # LOAD CANDIDATES
    # ================================================================
    candidates = (
        Candidate.objects
        .select_related("user")
        .all()
        .order_by("-id")
    )

    # ================================================================
    # LOAD ASSIGNMENTS
    # ================================================================
    assignments = (
        AgentClient.objects
        .select_related(
            "agent",
            "candidate",
        )
        .order_by("-created_at")
    )

    # ================================================================
    # RENDER
    # ================================================================
    return render(
        request,
        "core/settings.html",
        {
            "role": get_role(request.user),

            "settings_map": settings_map,

            "companies": companies,

            "users": users,

            "agents": agents,

            "candidates": candidates,

            "assignments": assignments,
            "hr_team_enabled": get_role(request.user) == "hr",
            "hr_team_users": _hr_team_users(_hr_team_owner_for_user(request.user)) if get_role(request.user) == "hr" else [],
            "hr_team_extra_count": max(len(_hr_team_users(_hr_team_owner_for_user(request.user))) - 1, 0) if get_role(request.user) == "hr" else 0,
            "hr_team_limit_reached": len(_hr_team_users(_hr_team_owner_for_user(request.user))) >= 3 if get_role(request.user) == "hr" else False,
            "macro_hr_is_enabled": _is_macro_kiosk_hr(request.user),
            "macro_hr_is_primary": bool(_is_macro_kiosk_hr(request.user) and _macro_kiosk_owner_for_user(request.user) and _macro_kiosk_owner_for_user(request.user).pk == request.user.pk),
            "macro_hr_team_users": _macro_kiosk_team_users(_macro_kiosk_owner_for_user(request.user)) if _is_macro_kiosk_hr(request.user) else [],
            "macro_hr_extra_count": max(len(_macro_kiosk_team_users(_macro_kiosk_owner_for_user(request.user))) - 1, 0) if _is_macro_kiosk_hr(request.user) else 0,
            "macro_hr_team_limit_reached": len(_macro_kiosk_team_users(_macro_kiosk_owner_for_user(request.user))) >= 3 if _is_macro_kiosk_hr(request.user) else False,
        },
    )

@login_required
def myprofile(request):
    """Display and update the authenticated user's My Profile data."""
    candidate = candidate_for_user(request.user)
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    employment_records = (
        EmploymentHistory.objects.filter(candidate=candidate).order_by("-id")
        if candidate else EmploymentHistory.objects.none()
    )
    employment_history = employment_records.first()

    if request.method == "POST":
        section = request.POST.get("profile_section", "").strip().lower()
        if not section:
            if any(k in request.POST for k in ["profile_option_14","profile_option_15","profile_option_16","profile_option_17","profile_option_18","profile_option_19","profile_option_20","profile_option_21","position_others"]):
                section = "position"
            elif any(k in request.POST for k in ["residential_address","residential_city","residential_state","residential_country","residential_pincode","permanent_address","permanent_city","permanent_state","permanent_country","permanent_pincode","permanent_same_as_residential"]):
                section = "address"
            elif any(k in request.POST for k in ["institution","education_location","yearfrom","yearto","qualification"]):
                section = "education"
            elif "lang" in request.POST:
                section = "language"

        # --------------------------------------------------------
        # PROFILE PHOTO
        # --------------------------------------------------------
        uploaded_photo = request.FILES.get("profile_photo") or request.FILES.get("file")
        if uploaded_photo:
            if uploaded_photo.size > 5 * 1024 * 1024:
                messages.error(request, "Profile image must be 5 MB or smaller.")
                return redirect("myprofile")

            if Path(uploaded_photo.name).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                messages.error(request, "Profile image must be JPG, JPEG, PNG or WEBP.")
                return redirect("myprofile")

            profile.profile_photo = uploaded_photo

        # --------------------------------------------------------
        # EMPLOYMENT HISTORY
        # --------------------------------------------------------
        employment_fields = {
            "employer_name", "employment_location", "superior", "position",
            "ssalary", "esalary", "reasons", "job_description",
            "employment_date_from", "employment_date_to",
        }

        if section == "employment" or employment_fields.intersection(request.POST.keys()):
            if not candidate:
                messages.error(request, "Candidate profile was not found.")
                return redirect("myprofile")

            from datetime import date
            from decimal import Decimal, InvalidOperation

            def parse_date(value):
                value = (value or "").strip()
                if not value:
                    return None
                try:
                    return date.fromisoformat(value)
                except (TypeError, ValueError):
                    return None

            def parse_decimal(value):
                value = (value or "").strip()
                if not value:
                    return None
                try:
                    return Decimal(value)
                except (InvalidOperation, ValueError, TypeError):
                    return None

            employment_id = request.POST.get("employment_id", "").strip()

            if employment_id:
                try:
                    employment = EmploymentHistory.objects.get(
                        pk=int(employment_id),
                        candidate=candidate,
                    )
                except (EmploymentHistory.DoesNotExist, ValueError, TypeError):
                    messages.error(request, "The selected employment record was not found.")
                    return redirect("myprofile")
            else:
                employment = EmploymentHistory(candidate=candidate)

            employment.date_from = parse_date(request.POST.get("employment_date_from"))
            employment.date_to = parse_date(request.POST.get("employment_date_to"))
            employment.employer_name = request.POST.get("employer_name", "").strip()
            employment.location = request.POST.get("employment_location", "").strip()
            employment.immediate_superior = request.POST.get("superior", "").strip()
            employment.position = request.POST.get("position", "").strip()
            employment.start_salary = parse_decimal(request.POST.get("ssalary"))
            employment.end_salary = parse_decimal(request.POST.get("esalary"))
            employment.reason_for_leaving = request.POST.get("reasons", "").strip()
            employment.job_description = request.POST.get("job_description", "").strip()
            employment.save()

            profile.save()
            messages.success(request, "Employment history updated successfully.")
            return redirect("myprofile")

        # --------------------------------------------------------
        # YOUR INFORMATION / ACCOUNT
        # --------------------------------------------------------
        first_name = request.POST.get("fname")
        middle_name = request.POST.get("mname")
        last_name = request.POST.get("lname")
        email = request.POST.get("email")
        phone = request.POST.get("phone")

        if email is not None:
            email = email.strip().lower()
            if not email:
                messages.error(request, "Email address is required.")
                return redirect("myprofile")

            if User.objects.exclude(pk=request.user.pk).filter(email__iexact=email).exists():
                messages.error(request, "That email address is already in use.")
                return redirect("myprofile")

            request.user.email = email
            request.user.username = email

        if first_name is not None:
            request.user.first_name = first_name.strip()

        if last_name is not None:
            request.user.last_name = last_name.strip()

        request.user.save()

        if middle_name is not None:
            profile.middle_name = middle_name.strip()

        if phone is not None:
            profile.phone = phone.strip()

        # --------------------------------------------------------
        # OTHER PROFILE MODALS -> JSON
        # --------------------------------------------------------
        profile_data = dict(profile.profile_data or {})

        section_keys = {
            "position": [f"profile_option_{i}" for i in range(1, 22)] + ["position_others"],
            "personal": ["passportnumber", "nationality", "dob", "age", "gender", "marital"],
            "family": ["father", "mother", "spouse", "children", "brothers", "sisters"],
            "address": [
                "address_option_house", "address_option_parents", "address_option_rented",
                "address_option_other", "address_others", "residential_address",
                "residential_city", "residential_state", "residential_country",
                "residential_pincode", "permanent_same_as_residential", "permanent_address",
                "permanent_city", "permanent_state", "permanent_country", "permanent_pincode",
            ],
            "health": ["height", "weight", "bmi"],
            "expectations": ["willing_to_travel", "willing_to_relocates", "own_transport", "lastsalary", "expectedsalary", "notice"],
            "education": ["institution", "education_location", "yearfrom", "yearto", "qualification"],
            "language": ["lang"],
            "activities": ["activities"],
            "references": ["ref1name", "ref1pos", "ref1com", "ref1email", "ref1phn", "ref2name", "ref2pos", "ref2com", "ref2email", "ref2phn"],
        }

        for key in section_keys.get(section, []):
            profile_data.pop(key, None)

        ignored = {
            "csrfmiddlewaretoken", "profile_section", "fname", "mname", "lname",
            "email", "phone", "employment_id", "save_section", "save_profile",
        } | employment_fields

        for key, values in request.POST.lists():
            if key in ignored or key.startswith("save_"):
                continue
            profile_data[key] = values[0] if len(values) == 1 else values

        if section == "position":
            labels = {
                "profile_option_14": "Analyst Programmer (Java / .Net)",
                "profile_option_15": "Product / Project Manager",
                "profile_option_16": "Business Manager / Sales / Marketing",
                "profile_option_17": "Finance / HR / Admin",
                "profile_option_18": "RPA Developer",
                "profile_option_19": "Consultant",
                "profile_option_20": "Designer",
                "profile_option_21": "Others",
            }
            selected = next((k for k in labels if profile_data.get(k)), None)
            profile_data["position_selected"] = (
                (profile_data.get("position_others") or "").strip() if selected == "profile_option_21"
                else labels[selected]
            ) if selected else ""

        if section == "address" and request.POST.get("permanent_same_as_residential"):
            profile_data["permanent_address"] = profile_data.get("residential_address", "")
            profile_data["permanent_city"] = profile_data.get("residential_city", "")
            profile_data["permanent_state"] = profile_data.get("residential_state", "")
            profile_data["permanent_country"] = profile_data.get("residential_country", "")
            profile_data["permanent_pincode"] = profile_data.get("residential_pincode", "")

        profile.profile_data = profile_data
        profile.save()

        if candidate:
            if first_name is not None or last_name is not None:
                candidate.full_name = " ".join(
                    value for value in [request.user.first_name, request.user.last_name] if value
                ).strip()
            if email is not None:
                candidate.email = email
            if phone is not None:
                candidate.phone = phone.strip()

            candidate.profile_data = profile_data
            candidate.save()

        messages.success(request, "Your profile has been updated successfully.")
        return redirect("myprofile")

    # Profile JSON from both sources. UserProfile values take precedence.
    profile_data = dict(candidate.profile_data or {}) if candidate else {}
    profile_data.update(profile.profile_data or {})
    if not profile_data.get("position_selected"):
        labels = {"profile_option_14":"Analyst Programmer (Java / .Net)","profile_option_15":"Product / Project Manager","profile_option_16":"Business Manager / Sales / Marketing","profile_option_17":"Finance / HR / Admin","profile_option_18":"RPA Developer","profile_option_19":"Consultant","profile_option_20":"Designer","profile_option_21":"Others"}
        selected = next((k for k in labels if profile_data.get(k)), None)
        if selected:
            profile_data["position_selected"] = profile_data.get("position_others") or labels[selected] if selected == "profile_option_21" else labels[selected]

    return render(request, "core/myprofile.html", {
        "candidate": candidate,
        "profile": profile,
        "employment_history": employment_history,
        "employment_records": employment_records,
        "profile_data": profile_data,
        "display_phone": profile.phone,
    })


@role_required("administration", "hr", "agent", "candidate")
def security(request):
    if request.method == "POST":
        old_password = request.POST.get("oldpass", "")
        new_password = request.POST.get("newpass", "")
        confirm = request.POST.get("confirmnewpass", "")
        if not request.user.check_password(old_password):
            messages.error(request, "Old password is incorrect.")
        elif len(new_password) < 8:
            messages.error(request, "New password must be at least 8 characters long.")
        elif new_password != confirm:
            messages.error(request, "New passwords do not match.")
        else:
            request.user.set_password(new_password)
            request.user.save(update_fields=["password"])
            update_session_auth_hash(request, request.user)
            messages.success(request, "Password updated successfully.")
            return redirect("security")
    return render(request, "core/security.html", {"role": get_role(request.user)})




from collections import defaultdict
from pathlib import Path

from django.contrib import messages
from django.shortcuts import redirect, render

# Keep your existing project imports for:
# role_required, candidate_for_user, CandidateDocument,
# MAX_UPLOAD_SIZE, ALLOWED_UPLOAD_EXTENSIONS, get_role


@role_required("candidate")
def mydata(request):
    candidate = candidate_for_user(request.user)

    if not candidate:
        messages.error(request, "Candidate profile was not found.")
        return redirect("dashboard")

    if request.method == "POST":
        action = request.POST.get("action", "").strip()

        if action == "upload":
            name = request.POST.get("dcname", "").strip()
            uploaded = request.FILES.get("document")

            if not name or not uploaded:
                messages.error(
                    request,
                    "Document category and file are required."
                )

            elif uploaded.size > MAX_UPLOAD_SIZE:
                messages.error(
                    request,
                    "Maximum file size is 1 MB."
                )

            elif Path(uploaded.name).suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
                messages.error(
                    request,
                    "This file type is not allowed."
                )

            else:
                # Create a separate record for every upload.
                # Previous CVs and other documents are retained.
                CandidateDocument.objects.create(
                    candidate=candidate,
                    name=name,
                    file=uploaded,
                )

                messages.success(
                    request,
                    "Document uploaded successfully."
                )

        elif action == "delete":
            document_id = request.POST.get("document_id")

            # Only delete a document belonging to this candidate.
            document = CandidateDocument.objects.filter(
                pk=document_id,
                candidate=candidate,
            ).first()

            if document:
                document.delete()
                messages.success(
                    request,
                    "Document deleted successfully."
                )
            else:
                messages.error(
                    request,
                    "Document not found or you do not have permission to delete it."
                )

        else:
            messages.error(request, "Invalid action.")

        return redirect("mydata")

    # Fetch this candidate's documents only.
    documents = list(
        candidate.documents.order_by("-uploaded_at", "-pk")
    )

    # Group uploaded files by their selected document category.
    grouped_documents = defaultdict(list)

    for document in documents:
        grouped_documents[document.name].append(document)

    # Keep the folders in the same order as the upload dropdown.
    category_order = [
        "Latest Curriculum Vitae",
        "Identity Card",
        "Payslips",
        "Educational Documents",
        "Achievements",
        "Experience Certificates",
        "Passport / Visa Copies",
        "Other Documents",
    ]

    document_groups = []

    for category in category_order:
        if category in grouped_documents:
            document_groups.append({
                "name": category,
                "documents": grouped_documents.pop(category),
            })

    # Include any existing categories not listed above.
    for category, category_documents in grouped_documents.items():
        document_groups.append({
            "name": category,
            "documents": category_documents,
        })

    return render(
        request,
        "core/mydata.html",
        {
            "role": get_role(request.user),
            "candidate": candidate,
            "documents": documents,
            "document_groups": document_groups,
        },
    )

def landing_page(request):
    return render(request, "core/landing.html")

def simple_page(request, page):
    allowed = {
        "faqs": "faqs.html",
        "terms": "terms-conditions.html",
        "privacy": "privacy-policy.html",
        "feedback": "feedback.html",
    }
    if page not in allowed:
        raise Http404
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    if page == "feedback" and request.method == "POST":
        message = request.POST.get("message", "").strip()
        try:
            rating = max(0, min(int(request.POST.get("rating", "0")), 5))
        except ValueError:
            rating = 0
        if not message:
            messages.error(request, "Please enter your feedback message.")
        else:
            Feedback.objects.create(
                candidate=candidate_for_user(request.user),
                message=message,
                rating=rating,
            )
            messages.success(request, "Feedback submitted successfully.")
            return redirect("feedback")
    return render(request, "core/" + allowed[page], {"role": get_role(request.user)})