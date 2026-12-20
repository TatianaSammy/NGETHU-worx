from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from inventory.models import Category, LaboratoryReagent
from standardization.forms import WorkflowStandardizationForm

User = get_user_model()


class WorkflowStandardizationFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "NCWSC88010",
            "stdtest@nairobiwater.co.ke",
            password="TestPassword123!",
            is_active=True,
            must_change_password=False,
        )
        self.cat = Category.objects.create(name="Standardization Test Reagents")
        self.edta = LaboratoryReagent.objects.create(rname="EDTA (Test)", category=self.cat)
        self.zncl2 = LaboratoryReagent.objects.create(rname="Zinc Chloride (Test)", category=self.cat)

    def test_workflow_form_excludes_remarks_and_help_texts(self):
        form = WorkflowStandardizationForm()
        self.assertNotIn("remarks", form.fields)
        self.assertEqual(
            list(form.fields.keys()),
            [
                "standard",
                "titrant",
                "standard_normality",
                "aliquot_volume_ml",
                "preparation_date",
                "titre1",
                "titre2",
                "titre3",
            ],
        )
        for field in form.fields.values():
            self.assertEqual(field.help_text, "")
        self.assertIn("ca-compact-select", form.fields["standard"].widget.attrs.get("class", ""))
        self.assertIn("ca-compact-input", form.fields["titre1"].widget.attrs.get("class", ""))

    def test_workflow_form_saves_and_computes_normality(self):
        form = WorkflowStandardizationForm(
            data={
                "standard": str(self.edta.pk),
                "titrant": str(self.zncl2.pk),
                "standard_normality": "0.0100",
                "aliquot_volume_ml": "25.00",
                "preparation_date": "2026-12-04",
                "titre1": "24.50",
                "titre2": "24.50",
                "titre3": "24.50",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        record = form.save(user=self.user)
        self.assertEqual(record.average_titre, Decimal("24.50"))
        self.assertEqual(record.actual_normality.quantize(Decimal("0.0001")), Decimal("0.0102"))
        self.assertIsNone(record.remarks)

    def test_alumina_forms_remove_lot_fields_and_require_standardization(self):
        from ca.forms import FormulaDrivenChemicalAnalysisForm
        from ca.models import ChemicalSpecification
        from standardization.models import Standardization

        std_alum = Standardization.objects.create(
            standard=self.edta,
            titrant=self.zncl2,
            standard_normality=Decimal("0.1000"),
            aliquot_volume_ml=Decimal("25.00"),
            titre1=Decimal("25.00"),
            titre2=Decimal("25.00"),
            titre3=Decimal("25.00"),
            preparation_date="2026-12-04",
            prepared_by=self.user,
        )
        znso4 = LaboratoryReagent.objects.create(rname="Zinc Sulphate (Test)", category=self.cat)
        std_pac = Standardization.objects.create(
            standard=self.edta,
            titrant=znso4,
            standard_normality=Decimal("0.0500"),
            aliquot_volume_ml=Decimal("25.00"),
            titre1=Decimal("25.00"),
            titre2=Decimal("25.00"),
            titre3=Decimal("25.00"),
            preparation_date="2026-12-04",
            prepared_by=self.user,
        )

        removed = {
            "reference_standard_name",
            "reference_standard_lot",
            "reagent_lot_numbers",
            "expanded_uncertainty",
            "uncertainty_coverage_factor",
            "inventory_equipment",
        }

        alum_spec = ChemicalSpecification.objects.filter(
            is_active=True,
            chemical__name__icontains="Aluminium Sulphate",
            parameter_name__icontains="Aluminium Oxide",
        ).select_related("method").first()
        if alum_spec:
            form = FormulaDrivenChemicalAnalysisForm(parameter=alum_spec)
            self.assertEqual(set(form.fields) & removed, set())
            self.assertTrue(form.fields["standardization"].required)

            missing_std = FormulaDrivenChemicalAnalysisForm(
                data={"V1": "9.5", "V2": "10.0", "V3": "10.5", "E": "10.0", "N1": "0.1"},
                parameter=alum_spec,
            )
            self.assertFalse(missing_std.is_valid())
            self.assertIn("standardization", missing_std.errors)

            ok_form = FormulaDrivenChemicalAnalysisForm(
                data={"standardization": str(std_alum.pk), "V1": "9.5", "V2": "10.0", "V3": "10.5", "E": "10.0"},
                parameter=alum_spec,
            )
            self.assertTrue(ok_form.is_valid(), ok_form.errors)
            self.assertEqual(ok_form.cleaned_data["N1"], Decimal("0.1000"))
            self.assertEqual(ok_form.cleaned_data["V"], Decimal("10.00000000"))

        pac_spec = ChemicalSpecification.objects.filter(
            is_active=True,
            chemical__name__icontains="Polyaluminium Chloride",
            parameter_name__icontains="Aluminium Oxide",
        ).select_related("method").first()
        if pac_spec:
            form = FormulaDrivenChemicalAnalysisForm(parameter=pac_spec)
            self.assertEqual(set(form.fields) & removed, set())
            self.assertTrue(form.fields["standardization"].required)

            missing_std = FormulaDrivenChemicalAnalysisForm(
                data={"V1": "25", "C1": "0.05", "V2": "10", "C2": "0.05", "V0": "20", "m": "1.0"},
                parameter=pac_spec,
            )
            self.assertFalse(missing_std.is_valid())
            self.assertIn("standardization", missing_std.errors)

            ok_form = FormulaDrivenChemicalAnalysisForm(
                data={"standardization": str(std_pac.pk), "V1": "25", "V2": "10", "V0": "20", "m": "1.0"},
                parameter=pac_spec,
            )
            self.assertTrue(ok_form.is_valid(), ok_form.errors)
            self.assertEqual(ok_form.cleaned_data["C1"], Decimal("0.0500"))
            self.assertEqual(ok_form.cleaned_data["C2"], Decimal("0.0500"))
