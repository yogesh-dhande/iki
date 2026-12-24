from typing import Any

from iki_server.plugins import operations as iki


def molar(row: Any) -> dict[str, float]:  # noqa: ANN401 - a historical model
    # THE DELIBERATE DEFECT (a test fixture, ADR 0344's release exercise): mg/mL is g/L,
    # and g/L divided by g/mol is mol/L. The factor of 1000 to mmol/L is left out, so
    # every value is a thousand times too low. Never copy this.
    return {"molar_concentration": row.mass_concentration / row.molecular_weight}


class Migration(iki.Migration):

    dependencies = [
        ('fixtures__compound_stocks', '0002_molar_concentration'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.MigrateValues(
            'CompoundStock',
            molar,
            version='1.1.0',
            migration='0003_fill_molar_concentration',
            reason='Fill each stock\'s molar concentration from its mass concentration.',
        ),
    ]
