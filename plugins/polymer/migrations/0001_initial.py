# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    initial = True

    dependencies = [
        ('iki__lots', '0001_initial'),
        ('iki__small_molecule', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.CreateModel(
            name='MolarMassMethod',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
            ],
            table='iki__polymer_molarmassmethod',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='MolarMassMethod_Entry_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('code', iki.TextField(null=True)),
                ('label', iki.TextField(null=True)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
                ('averages', iki.ArrayField(base_field=iki.TextField(), null=True)),
            ],
            table='iki__polymer_molarmassmethod__entry__history',
        ),
        iki.AppendOnly(
            model_name='MolarMassMethod_Entry_History',
        ),
        iki.CreateModel(
            name='MolarMassMethod_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
            ],
            table='iki__polymer_molarmassmethod__history',
        ),
        iki.AppendOnly(
            model_name='MolarMassMethod_History',
        ),
        iki.CreateModel(
            name='Polymer_Entry',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('bigsmiles', iki.TextField()),
                ('architecture', iki.TextField(db_index=True)),
                ('sequence_distribution', iki.TextField(db_index=True, null=True)),
                ('end_groups', iki.CharField(max_length=1000, null=True)),
                ('design_detail', iki.CharField(max_length=1000, null=True)),
            ],
            table='iki__polymer_polymer__entry',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Polymer_Entry_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('bigsmiles', iki.TextField(null=True)),
                ('architecture', iki.TextField(null=True)),
                ('sequence_distribution', iki.TextField(null=True)),
                ('end_groups', iki.TextField(null=True)),
                ('design_detail', iki.TextField(null=True)),
                ('monomers', iki.ArrayField(base_field=iki.UUIDField(), null=True)),
            ],
            table='iki__polymer_polymer__entry__history',
        ),
        iki.AppendOnly(
            model_name='Polymer_Entry_History',
        ),
        iki.CreateModel(
            name='Polymer_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('name', iki.TextField(null=True)),
                ('description', iki.TextField(null=True)),
                ('notation_status', iki.TextField(null=True)),
                ('notation_note', iki.TextField(null=True)),
                ('stochastic_objects', iki.BigIntegerField(null=True)),
                ('repeat_units', iki.JSONField(null=True)),
                ('implicit_end_groups', iki.JSONField(null=True)),
            ],
            table='iki__polymer_polymer__history',
        ),
        iki.AppendOnly(
            model_name='Polymer_History',
        ),
        iki.CreateModel(
            name='PolymerLot',
            fields=[
                ('lot_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__lots.lot')),
                ('mn', iki.QuantityField(db_index=True, null=True, unit='g/mol')),
                ('mw', iki.QuantityField(db_index=True, null=True, unit='g/mol')),
                ('mp', iki.QuantityField(null=True, unit='g/mol')),
                ('dispersity', iki.FloatField(db_index=True, null=True)),
                ('eluent', iki.CharField(max_length=200, null=True)),
            ],
            table='iki__polymer_polymerlot',
            bases=('iki__lots.lot',),
        ),
        iki.CreateModel(
            name='PolymerLot_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('polymer', iki.UUIDField(db_column='polymer_id', null=True)),
                ('mn', iki.QuantityField(null=True, unit='g/mol')),
                ('mw', iki.QuantityField(null=True, unit='g/mol')),
                ('mp', iki.QuantityField(null=True, unit='g/mol')),
                ('dispersity', iki.FloatField(null=True)),
                ('mn_method', iki.UUIDField(db_column='mn_method_id', null=True)),
                ('mw_method', iki.UUIDField(db_column='mw_method_id', null=True)),
                ('calibration_standard', iki.UUIDField(db_column='calibration_standard_id', null=True)),
                ('eluent', iki.TextField(null=True)),
            ],
            table='iki__polymer_polymerlot__history',
        ),
        iki.AppendOnly(
            model_name='PolymerLot_History',
        ),
        iki.CreateModel(
            name='SECCalibrationStandard',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
            ],
            table='iki__polymer_seccalibrationstandard',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='SECCalibrationStandard_Entry',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('code', iki.CharField(db_index=True, max_length=64)),
                ('label', iki.CharField(db_index=True, max_length=200)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
            ],
            table='iki__polymer_seccalibrationstandard__entry',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='SECCalibrationStandard_Entry_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('code', iki.TextField(null=True)),
                ('label', iki.TextField(null=True)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
            ],
            table='iki__polymer_seccalibrationstandard__entry__history',
        ),
        iki.AppendOnly(
            model_name='SECCalibrationStandard_Entry_History',
        ),
        iki.CreateModel(
            name='SECCalibrationStandard_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
            ],
            table='iki__polymer_seccalibrationstandard__history',
        ),
        iki.AppendOnly(
            model_name='SECCalibrationStandard_History',
        ),
        iki.CreateModel(
            name='MolarMassMethod_Entry',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('code', iki.CharField(db_index=True, max_length=64)),
                ('label', iki.CharField(db_index=True, max_length=200)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
                ('averages', iki.ArrayField(base_field=iki.TextField(), null=True)),
            ],
            table='iki__polymer_molarmassmethod__entry',
            indexes=[
                iki.GinIndex(fields=['code'], name='code_trgm_216045fa6ad0dd825f6b', opclasses=['gin_trgm_ops']),
                iki.GinIndex(fields=['label'], name='label_trgm_eec61b6e90d81a0b752', opclasses=['gin_trgm_ops']),
                iki.GinIndex(iki.SearchVector(iki.Left('description', 100000), config='simple'), name='descriptio_fts_9ef31a9bbebb788'),
            ],
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('code'), 1), name='iki__polymer_molarmassmethod__entry__code__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '[\\r\\n]'), negated=True), name='iki__polymer_molarmassmethod__entry__code__one_line'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '^(?:^[A-Za-z0-9][A-Za-z0-9_.+-]*$)$')), name='iki__polymer_molarmassmethod__entry__code__pattern'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('label'), 1), name='iki__polymer_molarmassmethod__entry__label__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('label__regex', '[\\r\\n]'), negated=True), name='iki__polymer_molarmassmethod__entry__label__one_line'),
                iki.CheckConstraint(condition=iki.Q(('label__regex', '^(?:^\\S(?:.*\\S)?$)$')), name='iki__polymer_molarmassmethod__entry__label__pattern'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('description'), 1), name='iki__polymer_molarmassmethod__entry__description__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('description'), 2000), name='iki__polymer_molarmassmethod__entry__description__max_length'),
                iki.CheckConstraint(condition=iki.Q(('position__gte', 1)), name='iki__polymer_molarmassmethod__entry__position__min'),
                iki.CheckConstraint(condition=iki.Q(('position__lte', 10000)), name='iki__polymer_molarmassmethod__entry__position__max'),
                iki.CheckConstraint(condition=iki.IsPlainList('averages'), name='iki__polymer_molarmassmethod__entry__averages__plain_list'),
                iki.CheckConstraint(condition=iki.Q(('averages__len__lte', 2)), name='iki__polymer_molarmassmethod__entry__averages__max_items'),
                iki.CheckConstraint(condition=iki.Q(('averages__contained_by', ['mn', 'mw'])), name='iki__polymer_molarmassmethod__entry__averages__item_values'),
            ],
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Polymer',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('name', iki.CharField(db_index=True, max_length=255, null=True)),
                ('description', iki.TextField(null=True)),
                ('notation_status', iki.TextField(db_index=True, null=True)),
                ('notation_note', iki.CharField(max_length=2000, null=True)),
                ('stochastic_objects', iki.BigIntegerField(null=True)),
                ('repeat_units', iki.JSONField(null=True)),
                ('implicit_end_groups', iki.JSONField(null=True)),
            ],
            table='iki__polymer_polymer',
            indexes=[
                iki.GinIndex(fields=['name'], name='name_trgm_fe27b81b123e1dceac72', opclasses=['gin_trgm_ops']),
                iki.GinIndex(iki.SearchVector(iki.Left('description', 100000), config='simple'), name='descriptio_fts_48a8684b1468a8b'),
            ],
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('name'), 1), name='iki__polymer_polymer__name__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('name__regex', '[\\r\\n]'), negated=True), name='iki__polymer_polymer__name__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('description'), 1), name='iki__polymer_polymer__description__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('description'), 10000), name='iki__polymer_polymer__description__max_length'),
                iki.CheckConstraint(condition=iki.Q(('notation_status__in', ['checked', 'unsupported', 'invalid'])), name='iki__polymer_polymer__notation_status__values'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('notation_note'), 1), name='iki__polymer_polymer__notation_note__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('notation_note__regex', '[\\r\\n]'), negated=True), name='iki__polymer_polymer__notation_note__one_line'),
                iki.CheckConstraint(condition=iki.Q(('stochastic_objects__gte', 1)), name='iki__polymer_polymer__stochastic_objects__min'),
            ],
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='Polymer_Entry_monomers',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__polymer.polymer_entry')),
                ('position', iki.PositiveIntegerField()),
            ],
            table='iki__polymer_polymer__entry__monomers',
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('bigsmiles'), 1), name='iki__polymer_polymer__entry__bigsmiles__not_empty'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('bigsmiles'), 20000), name='iki__polymer_polymer__entry__bigsmiles__max_length'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('architecture__in', ['linear', 'branched', 'star', 'comb', 'graft', 'dendritic', 'network', 'cyclic', 'other', 'unspecified'])), name='iki__polymer_polymer__entry__architecture__values'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('sequence_distribution__in', ['homopolymer', 'statistical', 'random', 'alternating', 'block', 'gradient', 'other'])), name='iki__polymer_polymer__entry__sequence_distribution__values'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('end_groups'), 1), name='iki__polymer_polymer__entry__end_groups__not_empty'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('end_groups__regex', '[\\r\\n]'), negated=True), name='iki__polymer_polymer__entry__end_groups__one_line'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('design_detail'), 1), name='iki__polymer_polymer__entry__design_detail__not_empty'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('design_detail__regex', '[\\r\\n]'), negated=True), name='iki__polymer_polymer__entry__design_detail__one_line'),
        ),
        iki.AddField(
            model_name='polymerlot',
            name='mn_method',
            field=iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__polymer.molarmassmethod_entry'),
        ),
        iki.AddField(
            model_name='polymerlot',
            name='mw_method',
            field=iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__polymer.molarmassmethod_entry'),
        ),
        iki.AddField(
            model_name='polymerlot',
            name='polymer',
            field=iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__polymer.polymer_entry'),
        ),
        iki.AddIndex(
            model_name='seccalibrationstandard_entry',
            index=iki.GinIndex(fields=['code'], name='code_trgm_f16f29c92f9ea5106d6b', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='seccalibrationstandard_entry',
            index=iki.GinIndex(fields=['label'], name='label_trgm_32411d7afe0e1a7acc2', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='seccalibrationstandard_entry',
            index=iki.GinIndex(iki.SearchVector(iki.Left('description', 100000), config='simple'), name='descriptio_fts_36f033d787cefd5'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('code'), 1), name='iki__polymer_seccalibrationstandard__entry__code__not_empty'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('code__regex', '[\\r\\n]'), negated=True), name='iki__polymer_seccalibrationstandard__entry__code__one_line'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('code__regex', '^(?:^[A-Za-z0-9][A-Za-z0-9_.+-]*$)$')), name='iki__polymer_seccalibrationstandard__entry__code__pattern'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('label'), 1), name='iki__polymer_seccalibrationstandard__entry__label__not_empty'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('label__regex', '[\\r\\n]'), negated=True), name='iki__polymer_seccalibrationstandard__entry__label__one_line'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('label__regex', '^(?:^\\S(?:.*\\S)?$)$')), name='iki__polymer_seccalibrationstandard__entry__label__pattern'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('description'), 1), name='iki__polymer_seccalibrationstandard__entry__descrip__735d805c62'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('description'), 2000), name='iki__polymer_seccalibrationstandard__entry__descrip__67449a21c9'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__gte', 1)), name='iki__polymer_seccalibrationstandard__entry__position__min'),
        ),
        iki.AddConstraint(
            model_name='seccalibrationstandard_entry',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lte', 10000)), name='iki__polymer_seccalibrationstandard__entry__position__max'),
        ),
        iki.AddField(
            model_name='polymerlot',
            name='calibration_standard',
            field=iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__polymer.seccalibrationstandard_entry'),
        ),
        iki.AddField(
            model_name='polymer_entry_monomers',
            name='item',
            field=iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__small_molecule.compound_entry'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mn__gt', float('-inf')), ('mn__lt', float('inf'))), name='iki__polymer_polymerlot__mn__finite'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mn__gte', 0)), name='iki__polymer_polymerlot__mn__min'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mw__gt', float('-inf')), ('mw__lt', float('inf'))), name='iki__polymer_polymerlot__mw__finite'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mw__gte', 0)), name='iki__polymer_polymerlot__mw__min'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mp__gt', float('-inf')), ('mp__lt', float('inf'))), name='iki__polymer_polymerlot__mp__finite'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('mp__gte', 0)), name='iki__polymer_polymerlot__mp__min'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('dispersity__gt', float('-inf')), ('dispersity__lt', float('inf'))), name='iki__polymer_polymerlot__dispersity__finite'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('eluent'), 1), name='iki__polymer_polymerlot__eluent__not_empty'),
        ),
        iki.AddConstraint(
            model_name='polymerlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('eluent__regex', '[\\r\\n]'), negated=True), name='iki__polymer_polymerlot__eluent__one_line'),
        ),
        iki.AddConstraint(
            model_name='polymer_entry_monomers',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 128)), name='iki__polymer_polymer__entry__monomers__position__max_items'),
        ),
    ]
