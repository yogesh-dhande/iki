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
            name='CompoundStock_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('name', iki.TextField(null=True)),
                ('compound', iki.TextField(null=True)),
                ('solvent', iki.TextField(null=True)),
                ('molecular_weight', iki.QuantityField(null=True, unit='g/mol')),
                ('mass_concentration', iki.QuantityField(null=True, unit='mg/mL')),
                ('certificate', iki.UUIDField(db_column='certificate_id', null=True)),
            ],
            table='fixtures__compound_stocks_compoundstock__history',
        ),
        iki.AppendOnly(
            model_name='CompoundStock_History',
        ),
        iki.CreateModel(
            name='CompoundStock',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('name', iki.CharField(db_index=True, max_length=200)),
                ('compound', iki.CharField(max_length=200)),
                ('solvent', iki.CharField(max_length=100, null=True)),
                ('molecular_weight', iki.QuantityField(unit='g/mol')),
                ('mass_concentration', iki.QuantityField(unit='mg/mL')),
                ('certificate', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.FILE)),
            ],
            table='fixtures__compound_stocks_compoundstock',
            indexes=[
                iki.GinIndex(fields=['name'], name='name_trgm_d9d3ca93d1846adfebb1', opclasses=['gin_trgm_ops']),
            ],
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('name'), 1), name='fixtures__compound_stocks_compoundstock__name__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('name__regex', '[\\r\\n]'), negated=True), name='fixtures__compound_stocks_compoundstock__name__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('compound'), 1), name='fixtures__compound_stocks_compoundstock__compound__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('compound__regex', '[\\r\\n]'), negated=True), name='fixtures__compound_stocks_compoundstock__compound__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('solvent'), 1), name='fixtures__compound_stocks_compoundstock__solvent__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('solvent__regex', '[\\r\\n]'), negated=True), name='fixtures__compound_stocks_compoundstock__solvent__one_line'),
                iki.CheckConstraint(condition=iki.Q(('molecular_weight__gt', float('-inf')), ('molecular_weight__lt', float('inf'))), name='fixtures__compound_stocks_compoundstock__molecular___3ce928af02'),
                iki.CheckConstraint(condition=iki.Q(('molecular_weight__gte', 0)), name='fixtures__compound_stocks_compoundstock__molecular_weight__min'),
                iki.CheckConstraint(condition=iki.Q(('mass_concentration__gt', float('-inf')), ('mass_concentration__lt', float('inf'))), name='fixtures__compound_stocks_compoundstock__mass_conce__f692fbcd53'),
                iki.CheckConstraint(condition=iki.Q(('mass_concentration__gte', 0)), name='fixtures__compound_stocks_compoundstock__mass_conce__c6a579ced1'),
            ],
            bases=(iki.ENTITY,),
        ),
    ]
