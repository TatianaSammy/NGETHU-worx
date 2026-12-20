"""Shared authorization rules and executive permission messaging for CA."""

from django.core.exceptions import PermissionDenied


def format_user_full_name(user):
    """Return a clean executive display name for a user."""
    if user is None:
        return ""
    full_name = (user.get_full_name() or "").strip() if hasattr(user, "get_full_name") else ""
    if full_name:
        return full_name
    username = (user.get_username() or "").strip() if hasattr(user, "get_username") else ""
    return username or str(user)


def _resolve_analysis_request_for_subject(subject):
    if subject is None:
        return None
    if hasattr(subject, "analysis_request"):
        req = getattr(subject, "analysis_request", None)
        if req is not None:
            return req
    if hasattr(subject, "assigned_analysts"):
        return subject
    if hasattr(subject, "analysis_requests"):
        return subject.analysis_requests.order_by("-pk").first()
    if hasattr(subject, "active_process"):
        proc = subject.active_process
        if proc is not None and getattr(proc, "analysis_request_id", None):
            return proc.analysis_request
    return None


def assigned_analysts_display_names(subject):
    """Return a formatted full-name list of the currently assigned analyst(s)."""
    names = []
    seen_ids = set()
    analysis_request = _resolve_analysis_request_for_subject(subject)
    if analysis_request is not None and hasattr(analysis_request, "assigned_analysts"):
        qs = analysis_request.assigned_analysts.all().order_by("first_name", "last_name", "pk")
        for analyst in qs:
            if analyst.pk in seen_ids:
                continue
            seen_ids.add(analyst.pk)
            label = format_user_full_name(analyst)
            if label:
                names.append(label)
        single = getattr(analysis_request, "assigned_analyst", None)
        if not names and single is not None:
            label = format_user_full_name(single)
            if label:
                names.append(label)
    if not names and subject is not None and hasattr(subject, "assigned_analyst"):
        single = getattr(subject, "assigned_analyst", None)
        if single is not None:
            label = format_user_full_name(single)
            if label:
                names.append(label)
    return ", ".join(names)


def assigned_analyst_consult_message(subject):
    """Return the standardized analyst-assignment denial message naming the assignee."""
    names = assigned_analysts_display_names(subject)
    consult_target = names or "the Laboratory Section Supervisor"
    return f"You are not assigned to perform this chemical analysis. Consult {consult_target}."


def eligible_chemist_cert_approvers(process=None):
    """Return active ChemicalCertApprover records with both signature and rubber stamp uploaded.

    Excludes any analyst who performed or was assigned to perform analysis on ``process``.
    """
    from ca.models import ChemicalCertApprover

    qs = (
        ChemicalCertApprover.objects.select_related("user")
        .filter(user__is_active=True)
        .exclude(signature="")
        .exclude(signature__isnull=True)
        .exclude(rubber_stamp="")
        .exclude(rubber_stamp__isnull=True)
        .order_by("user__first_name", "user__last_name", "user__username")
    )
    if process is not None:
        performing_ids = set(getattr(process, "performing_analyst_ids", set()) or set())
        if performing_ids:
            qs = qs.exclude(user_id__in=performing_ids)
    return qs


def authorized_cert_approver_names(process=None):
    """Return comma-separated full names of eligible Chemist / Chemical Cert Approvers."""
    names = []
    seen = set()
    for approver in eligible_chemist_cert_approvers(process):
        label = format_user_full_name(approver.user)
        if label and label not in seen:
            seen.add(label)
            names.append(label)
    return ", ".join(names)


def validate_chemist_cert_approver(user, process=None, *, exc_class=None):
    """Validate strict Chemist Review & CoA Approver eligibility.

    Requires an active user with review/CoA approval authority (or superuser),
    who is NOT a performing/assigned analyst on ``process``, AND who has an
    active ``ChemicalCertApprover`` profile containing both ``signature`` and
    ``rubber_stamp`` files (enforced even for superusers).
    Returns the user's ``ChemicalCertApprover`` instance when valid.
    """
    from django.core.exceptions import PermissionDenied
    from ca.models import ChemicalCertApprover

    if exc_class is None:
        exc_class = PermissionDenied

    if not user or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        raise exc_class("Active authenticated Chemist & Certificate Approver credentials are required.")

    if process is not None and process.is_analysis_performer(user):
        consult_target = authorized_cert_approver_names(process) or "the Quality Assurance Chemist"
        raise exc_class(
            "Segregation of duties violation: the performing or assigned analyst cannot perform Chemist Review "
            f"or issue the Certificate of Analysis. Consult {consult_target}."
        )

    has_perm = (
        getattr(user, "is_superuser", False)
        or user.has_perm("ca.review_chemical_analysis")
        or user.has_perm("ca.approve_chemical_coa")
    )
    if not has_perm:
        consult_target = authorized_cert_approver_names(process) or "an authorized Chemical Cert Approver"
        raise exc_class(
            f"You are not authorized to perform Chemist Review and Certificate of Analysis issuance. Consult {consult_target}."
        )

    approver = ChemicalCertApprover.objects.select_related("user").filter(user_id=user.pk).first()
    if approver is None:
        consult_target = authorized_cert_approver_names(process) or "an authorized Chemical Cert Approver"
        raise exc_class(
            "Only users listed in Chemical Cert Approvers with a digital signature and official rubber stamp "
            f"may review results and issue Certificates of Analysis. Consult {consult_target}."
        )

    missing_assets = []
    if not getattr(approver, "signature", None) or not getattr(approver.signature, "name", ""):
        missing_assets.append("digital signature")
    if not getattr(approver, "rubber_stamp", None) or not getattr(approver.rubber_stamp, "name", ""):
        missing_assets.append("official rubber stamp")
    if missing_assets:
        missing_text = " and ".join(missing_assets)
        raise exc_class(
            f"Your Chemical Cert Approver profile is missing a {missing_text}. "
            "Upload both assets before completing Chemist Review and Certificate of Analysis issuance."
        )

    return approver


def require_ca_actor(actor, permission=None, *, plant_id=None, active=True):
    """Authorize a CA command consistently across views, admin, and tasks.

    A system action must use an explicit service path rather than passing an
    anonymous or inactive user as an actor. Active superusers bypass CA
    permissions and treatment-plant scope, matching the project policy.
    """
    if actor is None or not getattr(actor, "is_authenticated", False):
        raise PermissionDenied("Authentication required to perform this chemical analysis operation.")
    if active and not getattr(actor, "is_active", False):
        raise PermissionDenied("Access restricted: Your account is currently inactive.")
    if getattr(actor, "is_superuser", False):
        return actor
    if permission and not actor.has_perm(permission):
        raise PermissionDenied("Access restricted: Insufficient privileges for this chemical analysis operation.")
    if plant_id is not None and getattr(actor, "assigned_treatment_plant_id", None) != plant_id:
        raise PermissionDenied("Access restricted: This record belongs to another treatment plant.")
    return actor
