# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    initial = True

    dependencies = [
        ('iki__protein', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.CreateModel(
            name='Conjugate',
            fields=[
                ('complex_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__core.complex')),
            ],
            table='iki__conjugate_conjugate',
            bases=('iki__core.complex',),
        ),
        iki.CreateModel(
            name='Conjugate_Entry',
            fields=[
                ('complex_entry_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__core.complex_entry')),
                ('conjugate_class', iki.TextField(db_index=True, null=True)),
                ('carrier_heavy_copies', iki.BigIntegerField(null=True)),
                ('carrier_light_copies', iki.BigIntegerField(null=True)),
            ],
            table='iki__conjugate_conjugate__entry',
            bases=('iki__core.complex_entry',),
        ),
        iki.CreateModel(
            name='Conjugate_Entry_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('conjugate_class', iki.TextField(null=True)),
                ('carrier_heavy_copies', iki.BigIntegerField(null=True)),
                ('carrier_light_copies', iki.BigIntegerField(null=True)),
            ],
            table='iki__conjugate_conjugate__entry__history',
        ),
        iki.AppendOnly(
            model_name='Conjugate_Entry_History',
        ),
        iki.CreateModel(
            name='Conjugate_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
            ],
            table='iki__conjugate_conjugate__history',
        ),
        iki.AppendOnly(
            model_name='Conjugate_History',
        ),
        iki.CreateModel(
            name='ConjugateLot',
            fields=[
                ('biologiclot_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__protein.biologiclot')),
                ('dar_method', iki.TextField(db_index=True, null=True)),
                ('distribution_method', iki.TextField(null=True)),
                ('dar', iki.FloatField(db_index=True, null=True)),
                ('distribution_dar', iki.FloatField(null=True)),
                ('unconjugated', iki.QuantityField(null=True, unit='%')),
                ('free_drug', iki.QuantityField(null=True, unit='%')),
            ],
            table='iki__conjugate_conjugatelot',
            bases=('iki__protein.biologiclot',),
        ),
        iki.CreateModel(
            name='ConjugateLot_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('conjugate', iki.UUIDField(db_column='conjugate_id', null=True)),
                ('dar_method', iki.TextField(null=True)),
                ('distribution_method', iki.TextField(null=True)),
                ('drug_loads', iki.JSONField(null=True)),
                ('dar', iki.FloatField(null=True)),
                ('distribution_dar', iki.FloatField(null=True)),
                ('unconjugated', iki.QuantityField(null=True, unit='%')),
                ('free_drug', iki.QuantityField(null=True, unit='%')),
            ],
            table='iki__conjugate_conjugatelot__history',
        ),
        iki.AppendOnly(
            model_name='ConjugateLot_History',
        ),
        iki.CreateModel(
            name='Conjugate_Entry_components',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__conjugate.conjugate_entry')),
                ('position', iki.PositiveIntegerField()),
                ('site', iki.CharField(max_length=200, null=True)),
                ('loss_formula', iki.CharField(max_length=200, null=True)),
                ('peg_grade', iki.CharField(max_length=200, null=True)),
            ],
            table='iki__conjugate_conjugate__entry__components',
        ),
        iki.AddConstraint(
            model_name='conjugate_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('conjugate_class__in', ['antibody_drug', 'protein_conjugate', 'pegylated_protein', 'oligo_conjugate'])), name='iki__conjugate_conjugate__entry__conjugate_class__values'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('carrier_heavy_copies__gte', 0)), name='iki__conjugate_conjugate__entry__carrier_heavy_copies__min'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('carrier_light_copies__gte', 0)), name='iki__conjugate_conjugate__entry__carrier_light_copies__min'),
        ),
        iki.CreateModel(
            name='ConjugateLot_drug_loads',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__conjugate.conjugatelot')),
                ('position', iki.PositiveIntegerField()),
                ('chain', iki.TextField(db_default='intact')),
                ('drug_load', iki.BigIntegerField()),
                ('area', iki.FloatField()),
            ],
            table='iki__conjugate_conjugatelot__drug_loads',
        ),
        iki.AddField(
            model_name='conjugatelot',
            name='conjugate',
            field=iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__conjugate.conjugate_entry'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('site'), 1), name='iki__conjugate_conjugate__entry__components__site__not_empty'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.Q(('site__regex', '[\\r\\n]'), negated=True), name='iki__conjugate_conjugate__entry__components__site__one_line'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('loss_formula'), 1), name='iki__conjugate_conjugate__entry__components__loss_f__92c429b21c'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.Q(('loss_formula__regex', '[\\r\\n]'), negated=True), name='iki__conjugate_conjugate__entry__components__loss_f__013f9100ef'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.Q(('loss_formula__regex', '^(none|((\\[[1-9][0-9]*[A-Z][a-z]?\\]|[A-Z][a-z]?)([1-9][0-9]*)?)+)$')), name='iki__conjugate_conjugate__entry__components__loss_f__d19211ba51'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('peg_grade'), 1), name='iki__conjugate_conjugate__entry__components__peg_gr__2743328d64'),
        ),
        iki.AddConstraint(
            model_name='conjugate_entry_components',
            constraint=iki.CheckConstraint(condition=iki.Q(('peg_grade__regex', '[\\r\\n]'), negated=True), name='iki__conjugate_conjugate__entry__components__peg_gr__60164502ea'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('chain__in', ['intact', 'light', 'heavy'])), name='iki__conjugate_conjugatelot__drug_loads__chain__values'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('drug_load__gte', 0)), name='iki__conjugate_conjugatelot__drug_loads__drug_load__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('drug_load__lte', 20)), name='iki__conjugate_conjugatelot__drug_loads__drug_load__max'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('area__gt', float('-inf')), ('area__lt', float('inf'))), name='iki__conjugate_conjugatelot__drug_loads__area__finite'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('area__gte', 0)), name='iki__conjugate_conjugatelot__drug_loads__area__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('area__lte', 100)), name='iki__conjugate_conjugatelot__drug_loads__area__max'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot_drug_loads',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 40)), name='iki__conjugate_conjugatelot__drug_loads__position__max_items'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('dar_method__in', ['hic', 'lc_ms_intact', 'lc_ms_reduced', 'rp_hplc_reduced', 'uv_vis'])), name='iki__conjugate_conjugatelot__dar_method__values'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('distribution_method__in', ['hic', 'lc_ms_intact', 'lc_ms_reduced', 'rp_hplc_reduced'])), name='iki__conjugate_conjugatelot__distribution_method__values'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('dar__gt', float('-inf')), ('dar__lt', float('inf'))), name='iki__conjugate_conjugatelot__dar__finite'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('dar__gte', 0)), name='iki__conjugate_conjugatelot__dar__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('dar__lte', 20)), name='iki__conjugate_conjugatelot__dar__max'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('distribution_dar__gt', float('-inf')), ('distribution_dar__lt', float('inf'))), name='iki__conjugate_conjugatelot__distribution_dar__finite'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('distribution_dar__gte', 0)), name='iki__conjugate_conjugatelot__distribution_dar__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('distribution_dar__lte', 20)), name='iki__conjugate_conjugatelot__distribution_dar__max'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('unconjugated__gt', float('-inf')), ('unconjugated__lt', float('inf'))), name='iki__conjugate_conjugatelot__unconjugated__finite'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('unconjugated__gte', 0)), name='iki__conjugate_conjugatelot__unconjugated__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('unconjugated__lte', 100)), name='iki__conjugate_conjugatelot__unconjugated__max'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('free_drug__gt', float('-inf')), ('free_drug__lt', float('inf'))), name='iki__conjugate_conjugatelot__free_drug__finite'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('free_drug__gte', 0)), name='iki__conjugate_conjugatelot__free_drug__min'),
        ),
        iki.AddConstraint(
            model_name='conjugatelot',
            constraint=iki.CheckConstraint(condition=iki.Q(('free_drug__lte', 100)), name='iki__conjugate_conjugatelot__free_drug__max'),
        ),
    ]
