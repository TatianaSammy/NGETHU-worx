from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from t.models import TreatmentPlant

from .mixins import CaWanjalaMixin
from .models import ChemicalInspectionCommitteeMember
from .services.inspection_committee import eligible_stores_committee_members


class CommitteeSecretarySelectionView(CaWanjalaMixin, View):
    """Set the selected Stores-section committee member as plant secretary."""

    permission_required_view = "ca.change_chemicalinspectioncommitteemember"
    http_method_names = ["post"]

    @staticmethod
    def eligible_members(plant_id):
        return eligible_stores_committee_members(plant_id)

    def _redirect_back(self, request, plant_id=None):
        return_to = request.POST.get("return_to", "")
        if url_has_allowed_host_and_scheme(
            return_to,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(return_to)

        dashboard = reverse("ca:dashboard")
        if plant_id and self.is_ca_superuser():
            return redirect(f"{dashboard}?{self.plant_query_param}={plant_id}")
        return redirect(dashboard)

    def post(self, request, *args, **kwargs):
        selected_plant = self.get_selected_plant()
        plant_id = selected_plant.pk if selected_plant else None
        posted_plant_id = request.POST.get("plant_id", "")

        if plant_id is None:
            messages.warning(request, "Select a treatment plant first to choose a secretary.")
            return self._redirect_back(request)

        if str(plant_id) != str(posted_plant_id):
            messages.error(request, "The treatment plant scope changed. Select the secretary again.")
            return self._redirect_back(request, plant_id)

        member_id = request.POST.get("committee_member", "")
        try:
            member_id = int(member_id)
        except (TypeError, ValueError):
            member_id = None

        if member_id is None:
            messages.error(request, "Choose an active Stores-section committee member.")
            return self._redirect_back(request, plant_id)

        with transaction.atomic():
            # Locking the plant serializes secretary changes even when no
            # secretary row exists yet, while the conditional unique index
            # remains the final database-level safeguard.
            TreatmentPlant.objects.select_for_update().get(pk=plant_id)
            active_committee = ChemicalInspectionCommitteeMember.objects.select_for_update().filter(
                treatment_plant_id=plant_id,
                is_active=True,
            )
            selected_member = self.eligible_members(plant_id).select_for_update().filter(
                pk=member_id,
            ).first()

            if selected_member is None:
                messages.error(request, "That user is not an active Stores-section committee member for this treatment plant.")
                return self._redirect_back(request, plant_id)

            current_secretary = active_committee.filter(
                role=ChemicalInspectionCommitteeMember.Role.SECRETARY,
            ).first()
            if current_secretary and current_secretary.pk != selected_member.pk:
                active_committee.filter(pk=current_secretary.pk).update(
                    role=ChemicalInspectionCommitteeMember.Role.MEMBER,
                    updated_at=timezone.now(),
                )

            if selected_member.role != ChemicalInspectionCommitteeMember.Role.SECRETARY:
                active_committee.filter(pk=selected_member.pk).update(
                    role=ChemicalInspectionCommitteeMember.Role.SECRETARY,
                    updated_at=timezone.now(),
                )

        messages.success(request, "Inspection Committee secretary updated.")
        return self._redirect_back(request, plant_id)
