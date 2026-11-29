# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    initial = True

    dependencies = [
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.CreateModel(
            name='OOSInvestigation_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('found_in', iki.UUIDField(db_column='found_in_id', null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('original', iki.UUIDField(db_column='original_id', null=True)),
                ('observed_by', iki.UUIDField(db_column='observed_by_id', null=True)),
                ('investigator', iki.UUIDField(db_column='investigator_id', null=True)),
                ('resolution', iki.TextField(null=True)),
                ('plan', iki.TextField(null=True)),
                ('findings', iki.TextField(null=True)),
                ('evidence', iki.UUIDField(db_column='evidence_id', null=True)),
                ('review', iki.TextField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__qc_oosinvestigation__history',
        ),
        iki.AppendOnly(
            model_name='OOSInvestigation_History',
        ),
        iki.CreateModel(
            name='SpecificationSchedule',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('context', iki.CharField(db_default='Release', max_length=120)),
                ('serves', iki.TextField(db_default='release')),
                ('grade', iki.CharField(max_length=120, null=True)),
                ('tested_through', iki.DateField(null=True)),
                ('material', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
            ],
            table='iki__qc_specificationschedule',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='SpecificationSchedule_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('material', iki.UUIDField(db_column='material_id', null=True)),
                ('context', iki.TextField(null=True)),
                ('serves', iki.TextField(null=True)),
                ('grade', iki.TextField(null=True)),
                ('versions', iki.ArrayField(base_field=iki.UUIDField(), null=True)),
                ('tested_through', iki.DateField(null=True)),
            ],
            table='iki__qc_specificationschedule__history',
        ),
        iki.AppendOnly(
            model_name='SpecificationSchedule_History',
        ),
        iki.CreateModel(
            name='SpecificationVersion',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('version', iki.CharField(max_length=100)),
                ('effective_from', iki.DateField()),
                ('source', iki.CharField(max_length=1000)),
                ('approval', iki.StateField(db_comment='A state field (ADR 0125): one of draft, approved.', db_default='draft', locking=['approved'], states=['draft', 'approved'])),
                ('schedule', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__qc.specificationschedule')),
            ],
            table='iki__qc_specificationversion',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='SpecificationVersion_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('schedule', iki.UUIDField(db_column='schedule_id', null=True)),
                ('version', iki.TextField(null=True)),
                ('effective_from', iki.DateField(null=True)),
                ('source', iki.TextField(null=True)),
                ('criteria', iki.JSONField(null=True)),
                ('approval', iki.TextField(null=True)),
            ],
            table='iki__qc_specificationversion__history',
        ),
        iki.AppendOnly(
            model_name='SpecificationVersion_History',
        ),
        iki.CreateModel(
            name='SpecificationVersion_criteria',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__qc.specificationversion')),
                ('position', iki.PositiveIntegerField()),
                ('test', iki.CharField(max_length=120)),
                ('method', iki.CharField(max_length=200)),
                ('kind', iki.TextField(db_default='numeric')),
                ('unit', iki.CharField(max_length=50, null=True)),
                ('lower', iki.CharField(max_length=17, null=True)),
                ('upper', iki.CharField(max_length=17, null=True)),
                ('rounding', iki.TextField(db_default='limit_places', null=True)),
                ('acceptance', iki.CharField(max_length=500, null=True)),
                ('procedure', iki.CharField(max_length=200, null=True)),
                ('procedure_revision', iki.CharField(max_length=80, null=True)),
                ('source', iki.CharField(max_length=1000, null=True)),
            ],
            table='iki__qc_specificationversion__criteria',
        ),
        iki.CreateModel(
            name='OOSInvestigation',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('resolution', iki.TextField(null=True)),
                ('plan', iki.TextField(null=True)),
                ('findings', iki.TextField(null=True)),
                ('review', iki.CharField(db_comment="A review state (ADR 0301): one of its pinned procedure flow's states.", max_length=50)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
                ('evidence', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.FILE)),
                ('found_in', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('investigator', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('lot', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('observed_by', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('original', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
            ],
            table='iki__qc_oosinvestigation',
            indexes=[
                iki.GinIndex(iki.SearchVector(iki.Left('plan', 100000), config='simple'), name='plan_fts_fab367025c476d36ea850'),
                iki.GinIndex(iki.SearchVector(iki.Left('findings', 100000), config='simple'), name='findings_fts_98bf250e69562c530'),
                iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_fcc965bfe849e9', opclasses=['gin_trgm_ops']),
                iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_25adc0da2229c5', opclasses=['gin_trgm_ops']),
            ],
            constraints=[
                iki.CheckConstraint(condition=iki.Q(('resolution__in', ['confirmed', 'invalidated', 'inconclusive'])), name='iki__qc_oosinvestigation__resolution__values'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('plan'), 1), name='iki__qc_oosinvestigation__plan__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('plan'), 4000), name='iki__qc_oosinvestigation__plan__max_length'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('findings'), 1), name='iki__qc_oosinvestigation__findings__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('findings'), 12000), name='iki__qc_oosinvestigation__findings__max_length'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__qc_oosinvestigation__review_procedure__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__qc_oosinvestigation__review_procedure__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__qc_oosinvestigation__review_flow__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__qc_oosinvestigation__review_flow__one_line'),
            ],
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='SpecificationSchedule_versions',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__qc.specificationschedule')),
                ('position', iki.PositiveIntegerField()),
                ('item', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__qc.specificationversion')),
            ],
            table='iki__qc_specificationschedule__versions',
        ),
        iki.AddConstraint(
            model_name='specificationschedule',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('context'), 1), name='iki__qc_specificationschedule__context__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationschedule',
            constraint=iki.CheckConstraint(condition=iki.Q(('context__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationschedule__context__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationschedule',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('grade'), 1), name='iki__qc_specificationschedule__grade__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationschedule',
            constraint=iki.CheckConstraint(condition=iki.Q(('grade__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationschedule__grade__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationschedule',
            constraint=iki.CheckConstraint(condition=iki.Q(('serves__in', ['release', 'shelf_life', 'release_and_shelf_life'])), name='iki__qc_specificationschedule__serves__values'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('test'), 1), name='iki__qc_specificationversion__criteria__test__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('test__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__test__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('method'), 1), name='iki__qc_specificationversion__criteria__method__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('method__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__method__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('kind__in', ['numeric', 'conforms'])), name='iki__qc_specificationversion__criteria__kind__values'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('unit'), 1), name='iki__qc_specificationversion__criteria__unit__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('unit__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__unit__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lower'), 1), name='iki__qc_specificationversion__criteria__lower__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__lower__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__qc_specificationversion__criteria__lower__pattern'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('upper'), 1), name='iki__qc_specificationversion__criteria__upper__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__upper__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__qc_specificationversion__criteria__upper__pattern'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('rounding__in', ['limit_places', 'unrounded'])), name='iki__qc_specificationversion__criteria__rounding__values'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('acceptance'), 1), name='iki__qc_specificationversion__criteria__acceptance__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('acceptance__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__acceptance__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('procedure'), 1), name='iki__qc_specificationversion__criteria__procedure__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('procedure__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__procedure__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('procedure_revision'), 1), name='iki__qc_specificationversion__criteria__procedure_r__b0291b3320'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('procedure_revision__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__procedure_r__6b1438a408'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('source'), 1), name='iki__qc_specificationversion__criteria__source__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('source__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__criteria__source__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion_criteria',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 50)), name='iki__qc_specificationversion__criteria__position__max_items'),
        ),
        iki.AddConstraint(
            model_name='specificationversion',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('version'), 1), name='iki__qc_specificationversion__version__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion',
            constraint=iki.CheckConstraint(condition=iki.Q(('version__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__version__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('source'), 1), name='iki__qc_specificationversion__source__not_empty'),
        ),
        iki.AddConstraint(
            model_name='specificationversion',
            constraint=iki.CheckConstraint(condition=iki.Q(('source__regex', '[\\r\\n]'), negated=True), name='iki__qc_specificationversion__source__one_line'),
        ),
        iki.AddConstraint(
            model_name='specificationversion',
            constraint=iki.CheckConstraint(condition=iki.Q(('approval__in', ['draft', 'approved'])), name='iki__qc_specificationversion__approval__known'),
        ),
        iki.AddConstraint(
            model_name='specificationschedule_versions',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 100)), name='iki__qc_specificationschedule__versions__position__max_items'),
        ),
    ]
