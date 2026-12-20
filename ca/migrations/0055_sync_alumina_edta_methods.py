import importlib

from django.db import migrations


def sync_all_alumina_edta_methods(apps, schema_editor):
    base = importlib.import_module("ca.migrations.0054_alumina_three_zinc_chloride_titres")
    database = schema_editor.connection.alias
    Specification = apps.get_model("ca", "ChemicalSpecification")
    Remark = apps.get_model("ca", "ChemicalSpecificationRemark")
    AnalysisMethod = apps.get_model("analysis_methods", "ChemicalAnalysisMethod")
    AnalysisInput = apps.get_model("ca", "ChemicalAnalysisInput")
    AnalysisRequest = apps.get_model("ca", "ChemicalAnalysisRequest")

    specifications = list(
        Specification.objects.using(database)
        .filter(is_active=True, method__method=base.METHOD_NAME)
        .select_related("method")
        .order_by("pk")
    )
    if not specifications:
        return

    correct_method = next(
        (
            method
            for method in AnalysisMethod.objects.using(database)
            .filter(method=base.METHOD_NAME)
            .order_by("-version")
            if base._correct_method(method)
        ),
        None,
    )
    if correct_method is None:
        previous = specifications[0].method
        version = (
            AnalysisMethod.objects.using(database)
            .filter(method=base.METHOD_NAME)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
            or 0
        ) + 1
        correct_method = AnalysisMethod.objects.using(database).create(
            method=base.METHOD_NAME,
            version=version,
            is_active=True,
            kebs_reference=base.METHOD_REFERENCE,
            formula=base.METHOD_FORMULA,
            inputs_structure=base.INPUTS,
            unit=base.METHOD_UNIT,
            rounding_precision=2,
            rounding_mode="HALF_UP",
            description=base.METHOD_DESCRIPTION,
            category="Chemical Analysis",
            tags=base.METHOD_TAGS,
            formula_hash=base._formula_hash(version),
        )
        if previous:
            AnalysisMethod.objects.using(database).filter(pk=previous.pk).update(is_active=False)

    AnalysisMethod.objects.using(database).filter(method=base.METHOD_NAME, is_active=True).exclude(
        pk=correct_method.pk
    ).update(is_active=False)
    if not correct_method.is_active:
        AnalysisMethod.objects.using(database).filter(pk=correct_method.pk).update(is_active=True)
    base._sync_input_rows(AnalysisInput, database, correct_method)

    target_specifications = {}
    for specification in specifications:
        if specification.method_id == correct_method.pk:
            target_specifications[(specification.chemical_id, specification.parameter_name)] = specification
            continue
        old_spec_id = specification.pk
        Specification.objects.using(database).filter(pk=old_spec_id).update(is_active=False)
        latest_version = (
            Specification.objects.using(database)
            .filter(chemical_id=specification.chemical_id, parameter_name=specification.parameter_name)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
            or specification.version
        )
        replacement = Specification.objects.using(database).create(
            chemical_id=specification.chemical_id,
            parameter_name=specification.parameter_name,
            unit=specification.unit,
            method_id=correct_method.pk,
            min_limit=specification.min_limit,
            max_limit=specification.max_limit,
            is_required=specification.is_required,
            is_active=True,
            requires_instrument=specification.requires_instrument,
            version=latest_version + 1,
        )
        prior_remarks = list(
            Remark.objects.using(database)
            .filter(specification_id=old_spec_id)
            .values("on_pass", "on_fail")
        )
        if prior_remarks:
            Remark.objects.using(database).bulk_create(
                [Remark(specification_id=replacement.pk, **remark) for remark in prior_remarks]
            )
        target_specifications[(specification.chemical_id, specification.parameter_name)] = replacement

    for request in AnalysisRequest.objects.using(database).filter(
        status__in=("PENDING", "IN_PROGRESS"),
    ).only("pk", "specification_snapshot").iterator():
        snapshot = request.specification_snapshot or {}
        items = snapshot.get("items") if isinstance(snapshot, dict) else None
        if not isinstance(items, list):
            continue
        changed = False
        for item in items:
            target = target_specifications.get((item.get("chemical_id"), item.get("parameter_name")))
            if target is None:
                continue
            item.update(
                {
                    "specification_id": target.pk,
                    "version": target.version,
                    "method_id": str(correct_method.pk),
                    "method_name": correct_method.method,
                    "method_version": correct_method.version,
                    "method_reference": correct_method.kebs_reference,
                    "method_formula_hash": correct_method.formula_hash,
                    "method_inputs": base.INPUTS,
                    "method_unit": correct_method.unit,
                    "method_rounding_precision": correct_method.rounding_precision,
                    "method_rounding_mode": correct_method.rounding_mode,
                }
            )
            changed = True
        if changed:
            AnalysisRequest.objects.using(database).filter(pk=request.pk).update(
                specification_snapshot=snapshot
            )


class Migration(migrations.Migration):
    dependencies = [
        ("ca", "0054_alumina_three_zinc_chloride_titres"),
    ]

    operations = [migrations.RunPython(sync_all_alumina_edta_methods, migrations.RunPython.noop)]
