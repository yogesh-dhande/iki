# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    dependencies = [
        ('fixtures__compound_stocks', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.AddField(
            model_name='compoundstock',
            name='molar_concentration',
            field=iki.QuantityField(null=True, unit='mmol/L'),
        ),
        iki.AddField(
            model_name='compoundstock_history',
            name='molar_concentration',
            field=iki.QuantityField(null=True, unit='mmol/L'),
        ),
        iki.AddConstraint(
            model_name='compoundstock',
            constraint=iki.CheckConstraint(condition=iki.Q(('molar_concentration__gt', float('-inf')), ('molar_concentration__lt', float('inf'))), name='fixtures__compound_stocks_compoundstock__molar_conc__2088b4d318'),
        ),
        iki.AddConstraint(
            model_name='compoundstock',
            constraint=iki.CheckConstraint(condition=iki.Q(('molar_concentration__gte', 0)), name='fixtures__compound_stocks_compoundstock__molar_conc__2f16d86af2'),
        ),
    ]
