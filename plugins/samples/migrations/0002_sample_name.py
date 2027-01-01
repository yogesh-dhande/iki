# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    dependencies = [
        ('iki__samples', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.AddField(
            model_name='sample',
            name='name',
            field=iki.CharField(db_index=True, max_length=160, null=True),
        ),
        iki.AddField(
            model_name='sample_history',
            name='name',
            field=iki.TextField(null=True),
        ),
        iki.AddIndex(
            model_name='sample',
            index=iki.GinIndex(fields=['name'], name='name_trgm_c3ff58dd9d0515198b96', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='sample',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('name'), 1), name='iki__samples_sample__name__not_empty'),
        ),
        iki.AddConstraint(
            model_name='sample',
            constraint=iki.CheckConstraint(condition=iki.Q(('name__regex', '[\\r\\n]'), negated=True), name='iki__samples_sample__name__one_line'),
        ),
    ]
