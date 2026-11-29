# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    initial = True

    dependencies = [
        ('iki__inventory', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.CreateModel(
            name='Measurement_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('test', iki.TextField(null=True)),
                ('method', iki.TextField(null=True)),
                ('kind', iki.TextField(null=True)),
                ('unit', iki.TextField(null=True)),
                ('lower', iki.TextField(null=True)),
                ('upper', iki.TextField(null=True)),
                ('rounding', iki.TextField(null=True)),
                ('acceptance', iki.TextField(null=True)),
                ('value', iki.FloatField(null=True)),
                ('reported', iki.TextField(null=True)),
                ('result', iki.TextField(null=True)),
                ('observation', iki.TextField(null=True)),
                ('outcome', iki.TextField(null=True)),
                ('study', iki.UUIDField(db_column='study_id', null=True)),
                ('pull', iki.UUIDField(db_column='pull_id', null=True)),
                ('pull_revision', iki.BigIntegerField(null=True)),
                ('condition', iki.TextField(null=True)),
                ('condition_label', iki.TextField(null=True)),
                ('time_point', iki.TextField(null=True)),
                ('elapsed_days', iki.BigIntegerField(null=True)),
                ('replicate', iki.BigIntegerField(null=True)),
                ('pulled_on', iki.DateField(null=True)),
                ('report', iki.UUIDField(db_column='report_id', null=True)),
                ('notes', iki.TextField(null=True)),
                ('review', iki.TextField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__stability_measurement__history',
        ),
        iki.AppendOnly(
            model_name='Measurement_History',
        ),
        iki.CreateModel(
            name='Pull_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('study', iki.UUIDField(db_column='study_id', null=True)),
                ('study_revision', iki.BigIntegerField(null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('tube', iki.UUIDField(db_column='tube_id', null=True)),
                ('amount', iki.FloatField(null=True)),
                ('amount_unit', iki.TextField(null=True)),
                ('condition', iki.TextField(null=True)),
                ('condition_label', iki.TextField(null=True)),
                ('time_point', iki.TextField(null=True)),
                ('interval', iki.BigIntegerField(null=True)),
                ('interval_unit', iki.TextField(null=True)),
                ('elapsed_days', iki.BigIntegerField(null=True)),
                ('replicate', iki.BigIntegerField(null=True)),
                ('tests', iki.ArrayField(base_field=iki.TextField(), null=True)),
                ('opens_on', iki.DateField(null=True)),
                ('due_on', iki.DateField(null=True)),
                ('closes_on', iki.DateField(null=True)),
                ('owner', iki.UUIDField(db_column='owner_id', null=True)),
                ('pulled_on', iki.DateField(null=True)),
                ('window_note', iki.TextField(null=True)),
                ('status', iki.TextField(null=True)),
            ],
            table='iki__stability_pull__history',
        ),
        iki.AppendOnly(
            model_name='Pull_History',
        ),
        iki.CreateModel(
            name='Study',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('name', iki.CharField(max_length=160)),
                ('protocol', iki.CharField(max_length=200)),
                ('protocol_revision', iki.CharField(max_length=40)),
                ('starts_on', iki.DateField()),
                ('design_justification', iki.TextField(null=True)),
                ('scheduled', iki.BooleanField(null=True)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
                ('lot', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('material', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('owner', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('supersedes', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__stability.study')),
            ],
            table='iki__stability_study',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Study_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('name', iki.TextField(null=True)),
                ('material', iki.UUIDField(db_column='material_id', null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('protocol', iki.TextField(null=True)),
                ('protocol_revision', iki.TextField(null=True)),
                ('supersedes', iki.UUIDField(db_column='supersedes_id', null=True)),
                ('starts_on', iki.DateField(null=True)),
                ('owner', iki.UUIDField(db_column='owner_id', null=True)),
                ('conditions', iki.JSONField(null=True)),
                ('time_points', iki.JSONField(null=True)),
                ('assignments', iki.JSONField(null=True)),
                ('test_plan', iki.JSONField(null=True)),
                ('design_justification', iki.TextField(null=True)),
                ('tests', iki.JSONField(null=True)),
                ('scheduled', iki.BooleanField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__stability_study__history',
        ),
        iki.AppendOnly(
            model_name='Study_History',
        ),
        iki.CreateModel(
            name='Pull',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('study_revision', iki.BigIntegerField(null=True)),
                ('amount', iki.FloatField()),
                ('amount_unit', iki.TextField()),
                ('condition', iki.CharField(db_index=True, max_length=24)),
                ('condition_label', iki.CharField(max_length=100)),
                ('time_point', iki.CharField(db_index=True, max_length=24)),
                ('interval', iki.BigIntegerField()),
                ('interval_unit', iki.TextField()),
                ('elapsed_days', iki.BigIntegerField(db_index=True)),
                ('replicate', iki.BigIntegerField()),
                ('tests', iki.ArrayField(base_field=iki.CharField(max_length=120), null=True)),
                ('opens_on', iki.DateField()),
                ('due_on', iki.DateField(db_index=True)),
                ('closes_on', iki.DateField()),
                ('pulled_on', iki.DateField(null=True)),
                ('window_note', iki.TextField(null=True)),
                ('status', iki.StateField(db_comment='A state field (ADR 0125): one of scheduled, pulled, missed.', db_default='scheduled', locking=['pulled', 'missed'], states=['scheduled', 'pulled', 'missed'])),
                ('lot', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('owner', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('tube', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__inventory.tube')),
                ('study', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__stability.study')),
            ],
            table='iki__stability_pull',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Measurement',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('test', iki.CharField(max_length=120)),
                ('method', iki.CharField(max_length=200)),
                ('kind', iki.TextField()),
                ('unit', iki.CharField(max_length=50, null=True)),
                ('lower', iki.CharField(max_length=17, null=True)),
                ('upper', iki.CharField(max_length=17, null=True)),
                ('rounding', iki.TextField(null=True)),
                ('acceptance', iki.CharField(max_length=500, null=True)),
                ('value', iki.FloatField(null=True)),
                ('reported', iki.CharField(max_length=400, null=True)),
                ('result', iki.TextField(null=True)),
                ('observation', iki.TextField(null=True)),
                ('outcome', iki.TextField(null=True)),
                ('pull_revision', iki.BigIntegerField(null=True)),
                ('condition', iki.CharField(db_index=True, max_length=24)),
                ('condition_label', iki.CharField(max_length=100)),
                ('time_point', iki.CharField(db_index=True, max_length=24)),
                ('elapsed_days', iki.BigIntegerField(db_index=True)),
                ('replicate', iki.BigIntegerField()),
                ('pulled_on', iki.DateField()),
                ('notes', iki.TextField(null=True)),
                ('review', iki.CharField(db_comment="A review state (ADR 0301): one of its pinned procedure flow's states.", max_length=50)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
                ('report', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.FILE)),
                ('pull', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__stability.pull')),
                ('study', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__stability.study')),
            ],
            table='iki__stability_measurement',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Study_assignments',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__stability.study')),
                ('position', iki.PositiveIntegerField()),
                ('condition', iki.CharField(max_length=24)),
                ('time_point', iki.CharField(max_length=24)),
                ('replicate', iki.BigIntegerField(db_default=1)),
                ('amount', iki.FloatField()),
                ('amount_unit', iki.TextField(db_default='uL')),
                ('tube', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__inventory.tube')),
            ],
            table='iki__stability_study__assignments',
        ),
        iki.CreateModel(
            name='Study_conditions',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__stability.study')),
                ('position', iki.PositiveIntegerField()),
                ('code', iki.CharField(max_length=24)),
                ('label', iki.CharField(max_length=100)),
                ('temperature', iki.FloatField()),
                ('temperature_tolerance', iki.FloatField(null=True)),
                ('humidity', iki.FloatField(null=True)),
                ('humidity_tolerance', iki.FloatField(null=True)),
            ],
            table='iki__stability_study__conditions',
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('code'), 1), name='iki__stability_study__conditions__code__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__conditions__code__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('label'), 1), name='iki__stability_study__conditions__label__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('label__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__conditions__label__one_line'),
                iki.CheckConstraint(condition=iki.Q(('temperature__gt', float('-inf')), ('temperature__lt', float('inf'))), name='iki__stability_study__conditions__temperature__finite'),
                iki.CheckConstraint(condition=iki.Q(('temperature__gte', -273.15)), name='iki__stability_study__conditions__temperature__min'),
                iki.CheckConstraint(condition=iki.Q(('temperature_tolerance__gt', float('-inf')), ('temperature_tolerance__lt', float('inf'))), name='iki__stability_study__conditions__temperature_tolerance__finite'),
                iki.CheckConstraint(condition=iki.Q(('temperature_tolerance__gte', 0)), name='iki__stability_study__conditions__temperature_tolerance__min'),
                iki.CheckConstraint(condition=iki.Q(('humidity__gt', float('-inf')), ('humidity__lt', float('inf'))), name='iki__stability_study__conditions__humidity__finite'),
                iki.CheckConstraint(condition=iki.Q(('humidity__gte', 0)), name='iki__stability_study__conditions__humidity__min'),
                iki.CheckConstraint(condition=iki.Q(('humidity__lte', 100)), name='iki__stability_study__conditions__humidity__max'),
                iki.CheckConstraint(condition=iki.Q(('humidity_tolerance__gt', float('-inf')), ('humidity_tolerance__lt', float('inf'))), name='iki__stability_study__conditions__humidity_tolerance__finite'),
                iki.CheckConstraint(condition=iki.Q(('humidity_tolerance__gte', 0)), name='iki__stability_study__conditions__humidity_tolerance__min'),
                iki.CheckConstraint(condition=iki.Q(('humidity_tolerance__lte', 100)), name='iki__stability_study__conditions__humidity_tolerance__max'),
                iki.CheckConstraint(condition=iki.Q(('position__lt', 12)), name='iki__stability_study__conditions__position__max_items'),
            ],
        ),
        iki.CreateModel(
            name='Study_test_plan',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__stability.study')),
                ('position', iki.PositiveIntegerField()),
                ('condition', iki.CharField(max_length=24)),
                ('time_point', iki.CharField(max_length=24)),
                ('test', iki.CharField(max_length=120)),
            ],
            table='iki__stability_study__test_plan',
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition'), 1), name='iki__stability_study__test_plan__condition__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('condition__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__test_plan__condition__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('time_point'), 1), name='iki__stability_study__test_plan__time_point__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('time_point__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__test_plan__time_point__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('test'), 1), name='iki__stability_study__test_plan__test__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('test__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__test_plan__test__one_line'),
                iki.CheckConstraint(condition=iki.Q(('position__lt', 2000)), name='iki__stability_study__test_plan__position__max_items'),
            ],
        ),
        iki.CreateModel(
            name='Study_tests',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__stability.study')),
                ('position', iki.PositiveIntegerField()),
                ('test', iki.CharField(max_length=120)),
                ('method', iki.CharField(max_length=200)),
                ('kind', iki.TextField(db_default='numeric')),
                ('unit', iki.CharField(max_length=50, null=True)),
            ],
            table='iki__stability_study__tests',
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('test'), 1), name='iki__stability_study__tests__test__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('test__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__tests__test__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('method'), 1), name='iki__stability_study__tests__method__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('method__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__tests__method__one_line'),
                iki.CheckConstraint(condition=iki.Q(('kind__in', ['numeric', 'conforms'])), name='iki__stability_study__tests__kind__values'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('unit'), 1), name='iki__stability_study__tests__unit__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('unit__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__tests__unit__one_line'),
                iki.CheckConstraint(condition=iki.Q(('position__lt', 30)), name='iki__stability_study__tests__position__max_items'),
            ],
        ),
        iki.CreateModel(
            name='Study_time_points',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__stability.study')),
                ('position', iki.PositiveIntegerField()),
                ('code', iki.CharField(max_length=24)),
                ('interval', iki.BigIntegerField()),
                ('unit', iki.TextField()),
                ('days_before', iki.BigIntegerField()),
                ('days_after', iki.BigIntegerField()),
            ],
            table='iki__stability_study__time_points',
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('code'), 1), name='iki__stability_study__time_points__code__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__time_points__code__one_line'),
                iki.CheckConstraint(condition=iki.Q(('interval__gte', 0)), name='iki__stability_study__time_points__interval__min'),
                iki.CheckConstraint(condition=iki.Q(('interval__lte', 3660)), name='iki__stability_study__time_points__interval__max'),
                iki.CheckConstraint(condition=iki.Q(('unit__in', ['day', 'week', 'month'])), name='iki__stability_study__time_points__unit__values'),
                iki.CheckConstraint(condition=iki.Q(('days_before__gte', 0)), name='iki__stability_study__time_points__days_before__min'),
                iki.CheckConstraint(condition=iki.Q(('days_before__lte', 365)), name='iki__stability_study__time_points__days_before__max'),
                iki.CheckConstraint(condition=iki.Q(('days_after__gte', 0)), name='iki__stability_study__time_points__days_after__min'),
                iki.CheckConstraint(condition=iki.Q(('days_after__lte', 365)), name='iki__stability_study__time_points__days_after__max'),
                iki.CheckConstraint(condition=iki.Q(('position__lt', 40)), name='iki__stability_study__time_points__position__max_items'),
            ],
        ),
        iki.AddIndex(
            model_name='study',
            index=iki.GinIndex(iki.SearchVector(iki.Left('design_justification', 100000), config='simple'), name='design_jus_fts_7d4f2cfc86e1efd'),
        ),
        iki.AddIndex(
            model_name='study',
            index=iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_e201d2a58649e7', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='study',
            index=iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_7c3f3d9c9641fe', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('name'), 1), name='iki__stability_study__name__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.Q(('name__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__name__one_line'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('protocol'), 1), name='iki__stability_study__protocol__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.Q(('protocol__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__protocol__one_line'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('protocol_revision'), 1), name='iki__stability_study__protocol_revision__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.Q(('protocol_revision__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__protocol_revision__one_line'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('design_justification'), 1), name='iki__stability_study__design_justification__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('design_justification'), 4000), name='iki__stability_study__design_justification__max_length'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__stability_study__review_procedure__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__review_procedure__one_line'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__stability_study__review_flow__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__review_flow__one_line'),
        ),
        iki.AddIndex(
            model_name='pull',
            index=iki.GinIndex(fields=['condition'], name='condition_trgm_b4e33d8d343b500', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='pull',
            index=iki.GinIndex(fields=['time_point'], name='time_point_trgm_4a51bc4bd7bf16', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='pull',
            index=iki.GinIndex(iki.SearchVector(iki.Left('window_note', 100000), config='simple'), name='window_not_fts_e4f3f5b933355a6'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('study_revision__gte', 1)), name='iki__stability_pull__study_revision__min'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount__gt', float('-inf')), ('amount__lt', float('inf'))), name='iki__stability_pull__amount__finite'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount__gte', 1e-06)), name='iki__stability_pull__amount__min'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount_unit__in', ['uL', 'mL', 'ug', 'mg'])), name='iki__stability_pull__amount_unit__values'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition'), 1), name='iki__stability_pull__condition__not_empty'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('condition__regex', '[\\r\\n]'), negated=True), name='iki__stability_pull__condition__one_line'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition_label'), 1), name='iki__stability_pull__condition_label__not_empty'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('condition_label__regex', '[\\r\\n]'), negated=True), name='iki__stability_pull__condition_label__one_line'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('time_point'), 1), name='iki__stability_pull__time_point__not_empty'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('time_point__regex', '[\\r\\n]'), negated=True), name='iki__stability_pull__time_point__one_line'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('interval__gte', 0)), name='iki__stability_pull__interval__min'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('interval__lte', 3660)), name='iki__stability_pull__interval__max'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('interval_unit__in', ['day', 'week', 'month'])), name='iki__stability_pull__interval_unit__values'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('elapsed_days__gte', 0)), name='iki__stability_pull__elapsed_days__min'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__gte', 1)), name='iki__stability_pull__replicate__min'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__lte', 20)), name='iki__stability_pull__replicate__max'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.IsPlainList('tests'), name='iki__stability_pull__tests__plain_list'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('tests__len__lte', 30)), name='iki__stability_pull__tests__max_items'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.AllLengthsBetween('tests', 1, None), name='iki__stability_pull__tests__item_length'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.NoneMatch('tests', '[\\r\\n]'), name='iki__stability_pull__tests__item_one_line'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('window_note'), 1), name='iki__stability_pull__window_note__not_empty'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('window_note'), 2000), name='iki__stability_pull__window_note__max_length'),
        ),
        iki.AddConstraint(
            model_name='pull',
            constraint=iki.CheckConstraint(condition=iki.Q(('status__in', ['scheduled', 'pulled', 'missed'])), name='iki__stability_pull__status__known'),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(iki.SearchVector(iki.Left('observation', 100000), config='simple'), name='observatio_fts_34e7625662dcbe6'),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(fields=['condition'], name='condition_trgm_44551198794d17e', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(fields=['time_point'], name='time_point_trgm_f615820b90949a', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(iki.SearchVector(iki.Left('notes', 100000), config='simple'), name='notes_fts_5f18df3aac2768900ff5'),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_c36a81a6386f72', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='measurement',
            index=iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_9128d61700fa50', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('test'), 1), name='iki__stability_measurement__test__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('test__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__test__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('method'), 1), name='iki__stability_measurement__method__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('method__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__method__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('kind__in', ['numeric', 'conforms'])), name='iki__stability_measurement__kind__values'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('unit'), 1), name='iki__stability_measurement__unit__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('unit__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__unit__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lower'), 1), name='iki__stability_measurement__lower__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__lower__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__stability_measurement__lower__pattern'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('upper'), 1), name='iki__stability_measurement__upper__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__upper__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__stability_measurement__upper__pattern'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('rounding__in', ['limit_places', 'unrounded'])), name='iki__stability_measurement__rounding__values'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('acceptance'), 1), name='iki__stability_measurement__acceptance__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('acceptance__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__acceptance__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('value__gt', float('-inf')), ('value__lt', float('inf'))), name='iki__stability_measurement__value__finite'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('reported'), 1), name='iki__stability_measurement__reported__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('reported__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__reported__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('result__in', ['conforms', 'does_not_conform'])), name='iki__stability_measurement__result__values'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('observation'), 1), name='iki__stability_measurement__observation__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('observation'), 2000), name='iki__stability_measurement__observation__max_length'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('outcome__in', ['pass', 'oos'])), name='iki__stability_measurement__outcome__values'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('pull_revision__gte', 1)), name='iki__stability_measurement__pull_revision__min'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition'), 1), name='iki__stability_measurement__condition__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('condition__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__condition__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition_label'), 1), name='iki__stability_measurement__condition_label__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('condition_label__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__condition_label__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('time_point'), 1), name='iki__stability_measurement__time_point__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('time_point__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__time_point__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('elapsed_days__gte', 0)), name='iki__stability_measurement__elapsed_days__min'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__gte', 1)), name='iki__stability_measurement__replicate__min'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__lte', 20)), name='iki__stability_measurement__replicate__max'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('notes'), 1), name='iki__stability_measurement__notes__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('notes'), 4000), name='iki__stability_measurement__notes__max_length'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__stability_measurement__review_procedure__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__review_procedure__one_line'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__stability_measurement__review_flow__not_empty'),
        ),
        iki.AddConstraint(
            model_name='measurement',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__stability_measurement__review_flow__one_line'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('condition'), 1), name='iki__stability_study__assignments__condition__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('condition__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__assignments__condition__one_line'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('time_point'), 1), name='iki__stability_study__assignments__time_point__not_empty'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('time_point__regex', '[\\r\\n]'), negated=True), name='iki__stability_study__assignments__time_point__one_line'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__gte', 1)), name='iki__stability_study__assignments__replicate__min'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('replicate__lte', 20)), name='iki__stability_study__assignments__replicate__max'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount__gt', float('-inf')), ('amount__lt', float('inf'))), name='iki__stability_study__assignments__amount__finite'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount__gte', 1e-06)), name='iki__stability_study__assignments__amount__min'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('amount_unit__in', ['uL', 'mL', 'ug', 'mg'])), name='iki__stability_study__assignments__amount_unit__values'),
        ),
        iki.AddConstraint(
            model_name='study_assignments',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 720)), name='iki__stability_study__assignments__position__max_items'),
        ),
    ]
