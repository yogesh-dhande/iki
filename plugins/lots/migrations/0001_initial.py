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
            name='Lot',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('lot_number', iki.CharField(db_index=True, max_length=100, null=True)),
                ('source', iki.TextField(db_index=True, null=True)),
                ('catalogue_number', iki.CharField(db_index=True, max_length=100, null=True)),
                ('made_on', iki.DateField(null=True)),
                ('received_on', iki.DateField(null=True)),
                ('retest_on', iki.DateField(null=True)),
                ('expires_on', iki.DateField(null=True)),
                ('storage', iki.CharField(max_length=200, null=True)),
                ('notes', iki.TextField(null=True)),
                ('requires_qa_release', iki.BooleanField(db_default=False, null=True)),
                ('release_requirement', iki.StateField(db_comment='A state field (ADR 0125): one of as_recorded, required, not_required.', db_default='as_recorded', states=['as_recorded', 'required', 'not_required'])),
                ('disposition', iki.StateField(db_comment='A state field (ADR 0125): one of quarantined, released, available, retest_due, rejected, expired.', db_default='quarantined', locking=['released', 'rejected', 'expired'], states=['quarantined', 'released', 'available', 'retest_due', 'rejected', 'expired'])),
                ('on_hold', iki.BooleanField(db_default=False, db_index=True, null=True)),
                ('hold_reason', iki.TextField(null=True)),
                ('held_as', iki.CharField(db_index=True, max_length=112, null=True)),
                ('held_because_revision', iki.BigIntegerField(null=True)),
                ('held_because', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('made_by', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('responsible', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('supplier', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__inventory.supplier_entry')),
            ],
            table='iki__lots_lot',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='GenericLot_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('of', iki.UUIDField(db_column='of_id', null=True)),
                ('unit', iki.TextField(null=True)),
                ('item', iki.TextField(null=True)),
                ('concentration', iki.QuantityField(null=True, unit='mg/mL')),
                ('purity', iki.QuantityField(null=True, unit='%')),
                ('purity_method', iki.UUIDField(db_column='purity_method_id', null=True)),
            ],
            table='iki__lots_genericlot__history',
        ),
        iki.AppendOnly(
            model_name='GenericLot_History',
        ),
        iki.CreateModel(
            name='IssuedCertificate_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('lot_revision', iki.BigIntegerField(null=True)),
            ],
            table='iki__lots_issuedcertificate__history',
        ),
        iki.AppendOnly(
            model_name='IssuedCertificate_History',
        ),
        iki.CreateModel(
            name='Lot_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('lot_number', iki.TextField(null=True)),
                ('source', iki.TextField(null=True)),
                ('supplier', iki.UUIDField(db_column='supplier_id', null=True)),
                ('catalogue_number', iki.TextField(null=True)),
                ('made_by', iki.UUIDField(db_column='made_by_id', null=True)),
                ('made_on', iki.DateField(null=True)),
                ('received_on', iki.DateField(null=True)),
                ('retest_on', iki.DateField(null=True)),
                ('expires_on', iki.DateField(null=True)),
                ('responsible', iki.UUIDField(db_column='responsible_id', null=True)),
                ('storage', iki.TextField(null=True)),
                ('certificates', iki.ArrayField(base_field=iki.UUIDField(), null=True)),
                ('notes', iki.TextField(null=True)),
                ('requires_qa_release', iki.BooleanField(null=True)),
                ('release_requirement', iki.TextField(null=True)),
                ('disposition', iki.TextField(null=True)),
                ('on_hold', iki.BooleanField(null=True)),
                ('hold_reason', iki.TextField(null=True)),
                ('held_as', iki.TextField(null=True)),
                ('held_because', iki.UUIDField(db_column='held_because_id', null=True)),
                ('held_because_revision', iki.BigIntegerField(null=True)),
            ],
            table='iki__lots_lot__history',
        ),
        iki.AppendOnly(
            model_name='Lot_History',
        ),
        iki.CreateModel(
            name='PurityMethod',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
            ],
            table='iki__lots_puritymethod',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='PurityMethod_Entry_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('code', iki.TextField(null=True)),
                ('label', iki.TextField(null=True)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
            ],
            table='iki__lots_puritymethod__entry__history',
        ),
        iki.AppendOnly(
            model_name='PurityMethod_Entry_History',
        ),
        iki.CreateModel(
            name='PurityMethod_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
            ],
            table='iki__lots_puritymethod__history',
        ),
        iki.AppendOnly(
            model_name='PurityMethod_History',
        ),
        iki.CreateModel(
            name='IssuedCertificate',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('lot_revision', iki.BigIntegerField(null=True)),
                ('lot', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
            ],
            table='iki__lots_issuedcertificate',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='PurityMethod_Entry',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('code', iki.CharField(db_index=True, max_length=64)),
                ('label', iki.CharField(db_index=True, max_length=200)),
                ('description', iki.TextField(null=True)),
                ('position', iki.BigIntegerField(null=True)),
            ],
            table='iki__lots_puritymethod__entry',
            indexes=[
                iki.GinIndex(fields=['code'], name='code_trgm_6d9e1c11fa1922031172', opclasses=['gin_trgm_ops']),
                iki.GinIndex(fields=['label'], name='label_trgm_c5c71dd32c8134f32a4', opclasses=['gin_trgm_ops']),
                iki.GinIndex(iki.SearchVector(iki.Left('description', 100000), config='simple'), name='descriptio_fts_a9315b9d521a3a4'),
            ],
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('code'), 1), name='iki__lots_puritymethod__entry__code__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '[\\r\\n]'), negated=True), name='iki__lots_puritymethod__entry__code__one_line'),
                iki.CheckConstraint(condition=iki.Q(('code__regex', '^(?:^[A-Za-z0-9][A-Za-z0-9_.+-]*$)$')), name='iki__lots_puritymethod__entry__code__pattern'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('label'), 1), name='iki__lots_puritymethod__entry__label__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('label__regex', '[\\r\\n]'), negated=True), name='iki__lots_puritymethod__entry__label__one_line'),
                iki.CheckConstraint(condition=iki.Q(('label__regex', '^(?:^\\S(?:.*\\S)?$)$')), name='iki__lots_puritymethod__entry__label__pattern'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('description'), 1), name='iki__lots_puritymethod__entry__description__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('description'), 2000), name='iki__lots_puritymethod__entry__description__max_length'),
                iki.CheckConstraint(condition=iki.Q(('position__gte', 1)), name='iki__lots_puritymethod__entry__position__min'),
                iki.CheckConstraint(condition=iki.Q(('position__lte', 10000)), name='iki__lots_puritymethod__entry__position__max'),
            ],
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='GenericLot',
            fields=[
                ('lot_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__lots.lot')),
                ('unit', iki.TextField()),
                ('item', iki.CharField(max_length=100, null=True)),
                ('concentration', iki.QuantityField(null=True, unit='mg/mL')),
                ('purity', iki.QuantityField(db_index=True, null=True, unit='%')),
                ('of', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('purity_method', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__lots.puritymethod_entry')),
            ],
            table='iki__lots_genericlot',
            bases=('iki__lots.lot',),
        ),
        iki.CreateModel(
            name='Lot_certificates',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__lots.lot')),
                ('position', iki.PositiveIntegerField()),
                ('item', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.FILE)),
            ],
            table='iki__lots_lot__certificates',
        ),
        iki.AddIndex(
            model_name='lot',
            index=iki.GinIndex(fields=['lot_number'], name='lot_number_trgm_0dc62e8b4465c5', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='lot',
            index=iki.GinIndex(fields=['catalogue_number'], name='catalogue_trgm_48c8fa5fed51246', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='lot',
            index=iki.GinIndex(iki.SearchVector(iki.Left('notes', 100000), config='simple'), name='notes_fts_513ab10053d543cb60af'),
        ),
        iki.AddIndex(
            model_name='lot',
            index=iki.GinIndex(iki.SearchVector(iki.Left('hold_reason', 100000), config='simple'), name='hold_reaso_fts_1e7c7c8b5cc2d6f'),
        ),
        iki.AddIndex(
            model_name='lot',
            index=iki.GinIndex(fields=['held_as'], name='held_as_trgm_5ad68c9ae48cac7a2', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lot_number'), 1), name='iki__lots_lot__lot_number__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('lot_number__regex', '[\\r\\n]'), negated=True), name='iki__lots_lot__lot_number__one_line'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('source__in', ['made', 'bought'])), name='iki__lots_lot__source__values'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('catalogue_number'), 1), name='iki__lots_lot__catalogue_number__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('catalogue_number__regex', '[\\r\\n]'), negated=True), name='iki__lots_lot__catalogue_number__one_line'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('storage'), 1), name='iki__lots_lot__storage__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('storage__regex', '[\\r\\n]'), negated=True), name='iki__lots_lot__storage__one_line'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('notes'), 1), name='iki__lots_lot__notes__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('notes'), 10000), name='iki__lots_lot__notes__max_length'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('release_requirement__in', ['as_recorded', 'required', 'not_required'])), name='iki__lots_lot__release_requirement__known'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('disposition__in', ['quarantined', 'released', 'available', 'retest_due', 'rejected', 'expired'])), name='iki__lots_lot__disposition__known'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('hold_reason'), 1), name='iki__lots_lot__hold_reason__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('hold_reason'), 2000), name='iki__lots_lot__hold_reason__max_length'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('held_as'), 1), name='iki__lots_lot__held_as__not_empty'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('held_as__regex', '[\\r\\n]'), negated=True), name='iki__lots_lot__held_as__one_line'),
        ),
        iki.AddConstraint(
            model_name='lot',
            constraint=iki.CheckConstraint(condition=iki.Q(('held_because_revision__gte', 1)), name='iki__lots_lot__held_because_revision__min'),
        ),
        iki.AddConstraint(
            model_name='issuedcertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('lot_revision__gte', 1)), name='iki__lots_issuedcertificate__lot_revision__min'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('unit__in', ['mg', 'mL', '1'])), name='iki__lots_genericlot__unit__values'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('item'), 1), name='iki__lots_genericlot__item__not_empty'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('item__regex', '[\\r\\n]'), negated=True), name='iki__lots_genericlot__item__one_line'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('concentration__gt', float('-inf')), ('concentration__lt', float('inf'))), name='iki__lots_genericlot__concentration__finite'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('concentration__gte', 0)), name='iki__lots_genericlot__concentration__min'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('purity__gt', float('-inf')), ('purity__lt', float('inf'))), name='iki__lots_genericlot__purity__finite'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('purity__gte', 0)), name='iki__lots_genericlot__purity__min'),
        ),
        iki.AddConstraint(
            model_name='genericlot',
            constraint=iki.CheckConstraint(condition=iki.Q(('purity__lte', 100)), name='iki__lots_genericlot__purity__max'),
        ),
        iki.AddConstraint(
            model_name='lot_certificates',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 20)), name='iki__lots_lot__certificates__position__max_items'),
        ),
    ]
