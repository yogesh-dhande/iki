# Made by `iki plugin makemigrations`. Review it, and commit it with the manifests it
# migrates: once a deployment has applied it, it never changes.

from iki_server.plugins import operations as iki


class Migration(iki.Migration):

    initial = True

    dependencies = [
        ('iki__plate_assays', '0001_initial'),
        ('iki__qc', '0001_initial'),
        ('iki_anchors', '0001_iki_0_1'),
    ]

    operations = [
        iki.CreateModel(
            name='CertificateOfAnalysis_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('certificate', iki.UUIDField(db_column='certificate_id', null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('lot_revision', iki.BigIntegerField(null=True)),
                ('coa', iki.JSONField(null=True)),
                ('digest', iki.TextField(null=True)),
                ('review', iki.TextField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__qc_release_certificateofanalysis__history',
        ),
        iki.AppendOnly(
            model_name='CertificateOfAnalysis_History',
        ),
        iki.CreateModel(
            name='ReleaseCase_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('lot_revision', iki.BigIntegerField(null=True)),
                ('lot_number', iki.TextField(null=True)),
                ('renumbered', iki.JSONField(null=True)),
                ('material', iki.UUIDField(db_column='material_id', null=True)),
                ('schedule', iki.UUIDField(db_column='schedule_id', null=True)),
                ('schedule_revision', iki.BigIntegerField(null=True)),
                ('context', iki.TextField(null=True)),
                ('grade', iki.TextField(null=True)),
                ('cycle', iki.BigIntegerField(null=True)),
                ('previous', iki.UUIDField(db_column='previous_id', null=True)),
                ('reason', iki.TextField(null=True)),
                ('superseded', iki.BooleanField(null=True)),
                ('specification', iki.UUIDField(db_column='specification_id', null=True)),
                ('specification_revision', iki.BigIntegerField(null=True)),
                ('version', iki.TextField(null=True)),
                ('testing_on', iki.DateField(null=True)),
                ('attempts', iki.JSONField(null=True)),
                ('sealed', iki.BooleanField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__qc_release_releasecase__history',
        ),
        iki.AppendOnly(
            model_name='ReleaseCase_History',
        ),
        iki.CreateModel(
            name='ReleaseCertificate',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('specification_revision', iki.BigIntegerField(null=True)),
                ('version', iki.CharField(max_length=100, null=True)),
                ('testing_on', iki.DateField(null=True)),
                ('report', iki.JSONField(null=True)),
                ('coa', iki.JSONField(null=True)),
                ('coa_digest', iki.CharField(db_index=True, max_length=64, null=True)),
                ('notes', iki.TextField(null=True)),
                ('review', iki.CharField(db_comment="A review state (ADR 0301): one of its pinned procedure flow's states.", max_length=50)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
            ],
            table='iki__qc_release_releasecertificate',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='ReleaseCertificate_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
                ('case', iki.UUIDField(db_column='case_id', null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('specification', iki.UUIDField(db_column='specification_id', null=True)),
                ('specification_revision', iki.BigIntegerField(null=True)),
                ('version', iki.TextField(null=True)),
                ('testing_on', iki.DateField(null=True)),
                ('report', iki.JSONField(null=True)),
                ('coa', iki.JSONField(null=True)),
                ('coa_digest', iki.TextField(null=True)),
                ('analysts', iki.ArrayField(base_field=iki.UUIDField(), null=True)),
                ('notes', iki.TextField(null=True)),
                ('review', iki.TextField(null=True)),
                ('review_procedure', iki.TextField(null=True)),
                ('review_flow', iki.TextField(null=True)),
            ],
            table='iki__qc_release_releasecertificate__history',
        ),
        iki.AppendOnly(
            model_name='ReleaseCertificate_History',
        ),
        iki.CreateModel(
            name='ReleaseOOSInvestigation',
            fields=[
                ('oosinvestigation_ptr', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to='iki__qc.oosinvestigation')),
            ],
            table='iki__qc_release_releaseoosinvestigation',
            bases=('iki__qc.oosinvestigation',),
        ),
        iki.CreateModel(
            name='ReleaseOOSInvestigation_History',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity_id', 'revision')),
                ('entity_id', iki.UUIDField()),
                ('revision', iki.PositiveIntegerField()),
            ],
            table='iki__qc_release_releaseoosinvestigation__history',
        ),
        iki.AppendOnly(
            model_name='ReleaseOOSInvestigation_History',
        ),
        iki.CreateModel(
            name='ReleaseTest_History',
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
                ('case', iki.UUIDField(db_column='case_id', null=True)),
                ('lot', iki.UUIDField(db_column='lot_id', null=True)),
                ('sequence', iki.BigIntegerField(null=True)),
                ('observed_by', iki.UUIDField(db_column='observed_by_id', null=True)),
                ('repeat_of', iki.UUIDField(db_column='repeat_of_id', null=True)),
                ('purpose', iki.TextField(null=True)),
                ('investigation', iki.UUIDField(db_column='investigation_id', null=True)),
                ('investigation_revision', iki.BigIntegerField(null=True)),
                ('evidence', iki.UUIDField(db_column='evidence_id', null=True)),
                ('evidence_revision', iki.BigIntegerField(null=True)),
                ('lab_report', iki.UUIDField(db_column='lab_report_id', null=True)),
            ],
            table='iki__qc_release_releasetest__history',
        ),
        iki.AppendOnly(
            model_name='ReleaseTest_History',
        ),
        iki.CreateModel(
            name='ReleaseCase',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('lot_revision', iki.BigIntegerField(null=True)),
                ('lot_number', iki.CharField(max_length=100, null=True)),
                ('schedule_revision', iki.BigIntegerField(null=True)),
                ('context', iki.CharField(max_length=120, null=True)),
                ('grade', iki.CharField(max_length=120, null=True)),
                ('cycle', iki.BigIntegerField(null=True)),
                ('reason', iki.TextField(null=True)),
                ('superseded', iki.BooleanField(null=True)),
                ('specification_revision', iki.BigIntegerField(null=True)),
                ('version', iki.CharField(max_length=100, null=True)),
                ('testing_on', iki.DateField(null=True)),
                ('attempts', iki.JSONField(null=True)),
                ('sealed', iki.BooleanField(null=True)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
                ('lot', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('material', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('previous', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releasecase')),
                ('schedule', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc.specificationschedule')),
                ('specification', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc.specificationversion')),
            ],
            table='iki__qc_release_releasecase',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='ReleaseCertificate_analysts',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__qc_release.releasecertificate')),
                ('position', iki.PositiveIntegerField()),
            ],
            table='iki__qc_release_releasecertificate__analysts',
        ),
        iki.CreateModel(
            name='ReleaseCase_renumbered',
            fields=[
                ('pk', iki.CompositePrimaryKey('entity', 'position')),
                ('entity', iki.ForeignKey(db_column='entity_id', on_delete=iki.CASCADE, related_name='+', to='iki__qc_release.releasecase')),
                ('position', iki.PositiveIntegerField()),
                ('was', iki.CharField(max_length=100)),
                ('lot_number', iki.CharField(max_length=100)),
                ('lot_revision', iki.BigIntegerField()),
                ('reason', iki.TextField()),
                ('by', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
            ],
            table='iki__qc_release_releasecase__renumbered',
            constraints=[
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('was'), 1), name='iki__qc_release_releasecase__renumbered__was__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('was__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__renumbered__was__one_line'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lot_number'), 1), name='iki__qc_release_releasecase__renumbered__lot_number__not_empty'),
                iki.CheckConstraint(condition=iki.Q(('lot_number__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__renumbered__lot_number__one_line'),
                iki.CheckConstraint(condition=iki.Q(('lot_revision__gte', 1)), name='iki__qc_release_releasecase__renumbered__lot_revision__min'),
                iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('reason'), 1), name='iki__qc_release_releasecase__renumbered__reason__not_empty'),
                iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('reason'), 2000), name='iki__qc_release_releasecase__renumbered__reason__max_length'),
                iki.CheckConstraint(condition=iki.Q(('position__lt', 20)), name='iki__qc_release_releasecase__renumbered__position__max_items'),
            ],
        ),
        iki.AddField(
            model_name='releasecertificate',
            name='case',
            field=iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releasecase'),
        ),
        iki.AddField(
            model_name='releasecertificate',
            name='lot',
            field=iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY),
        ),
        iki.AddField(
            model_name='releasecertificate',
            name='specification',
            field=iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc.specificationversion'),
        ),
        iki.CreateModel(
            name='CertificateOfAnalysis',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('lot_revision', iki.BigIntegerField(null=True)),
                ('coa', iki.JSONField(null=True)),
                ('digest', iki.CharField(db_index=True, max_length=64, null=True)),
                ('review', iki.CharField(db_comment="A review state (ADR 0301): one of its pinned procedure flow's states.", max_length=50)),
                ('review_procedure', iki.CharField(db_index=True, max_length=160, null=True)),
                ('review_flow', iki.CharField(db_index=True, max_length=50, null=True)),
                ('lot', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('certificate', iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releasecertificate')),
            ],
            table='iki__qc_release_certificateofanalysis',
            bases=(iki.ENTITY,),
        ),
        iki.CreateModel(
            name='ReleaseTest',
            fields=[
                ('entity', iki.OneToOneField(db_column='entity_id', on_delete=iki.PROTECT, parent_link=True, primary_key=True, related_name='+', serialize=False, to=iki.ENTITY)),
                ('test', iki.CharField(db_index=True, max_length=120, null=True)),
                ('method', iki.CharField(max_length=200, null=True)),
                ('kind', iki.TextField(null=True)),
                ('unit', iki.CharField(max_length=50, null=True)),
                ('lower', iki.CharField(max_length=17, null=True)),
                ('upper', iki.CharField(max_length=17, null=True)),
                ('rounding', iki.TextField(null=True)),
                ('acceptance', iki.CharField(max_length=500, null=True)),
                ('value', iki.FloatField(null=True)),
                ('reported', iki.CharField(max_length=400, null=True)),
                ('result', iki.TextField(null=True)),
                ('observation', iki.TextField(null=True)),
                ('outcome', iki.TextField(db_index=True, null=True)),
                ('sequence', iki.BigIntegerField(null=True)),
                ('purpose', iki.TextField(null=True)),
                ('investigation_revision', iki.BigIntegerField(null=True)),
                ('evidence_revision', iki.BigIntegerField(null=True)),
                ('case', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releasecase')),
                ('evidence', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__plate_assays.assayresult')),
                ('investigation', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releaseoosinvestigation')),
                ('lab_report', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.FILE)),
                ('lot', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.ENTITY)),
                ('observed_by', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to=iki.USER)),
                ('repeat_of', iki.ForeignKey(null=True, on_delete=iki.PROTECT, related_name='+', to='iki__qc_release.releasetest')),
            ],
            table='iki__qc_release_releasetest',
            bases=(iki.ENTITY,),
        ),
        iki.AddIndex(
            model_name='releasecase',
            index=iki.GinIndex(iki.SearchVector(iki.Left('reason', 100000), config='simple'), name='reason_fts_6e24d43bc1ab3b12d99'),
        ),
        iki.AddIndex(
            model_name='releasecase',
            index=iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_588a84013c7279', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='releasecase',
            index=iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_544f0f52153160', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('lot_revision__gte', 1)), name='iki__qc_release_releasecase__lot_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lot_number'), 1), name='iki__qc_release_releasecase__lot_number__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('lot_number__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__lot_number__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('schedule_revision__gte', 1)), name='iki__qc_release_releasecase__schedule_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('context'), 1), name='iki__qc_release_releasecase__context__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('context__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__context__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('grade'), 1), name='iki__qc_release_releasecase__grade__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('grade__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__grade__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('cycle__gte', 1)), name='iki__qc_release_releasecase__cycle__min'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('reason'), 1), name='iki__qc_release_releasecase__reason__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('reason'), 2000), name='iki__qc_release_releasecase__reason__max_length'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('specification_revision__gte', 1)), name='iki__qc_release_releasecase__specification_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('version'), 1), name='iki__qc_release_releasecase__version__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('version__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__version__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__qc_release_releasecase__review_procedure__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__review_procedure__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__qc_release_releasecase__review_flow__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecase',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecase__review_flow__one_line'),
        ),
        iki.AddField(
            model_name='releasecertificate_analysts',
            name='item',
            field=iki.ForeignKey(on_delete=iki.PROTECT, related_name='+', to=iki.USER),
        ),
        iki.AddIndex(
            model_name='releasecertificate',
            index=iki.GinIndex(fields=['coa_digest'], name='coa_digest_trgm_69218a15baffb0', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='releasecertificate',
            index=iki.GinIndex(iki.SearchVector(iki.Left('notes', 100000), config='simple'), name='notes_fts_3d925196352d8ad4e496'),
        ),
        iki.AddIndex(
            model_name='releasecertificate',
            index=iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_f217589398b9bf', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='releasecertificate',
            index=iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_be964c94bf181b', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('specification_revision__gte', 1)), name='iki__qc_release_releasecertificate__specification_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('version'), 1), name='iki__qc_release_releasecertificate__version__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('version__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecertificate__version__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('coa_digest'), 1), name='iki__qc_release_releasecertificate__coa_digest__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('coa_digest__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecertificate__coa_digest__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('notes'), 1), name='iki__qc_release_releasecertificate__notes__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('notes'), 10000), name='iki__qc_release_releasecertificate__notes__max_length'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__qc_release_releasecertificate__review_procedure__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecertificate__review_procedure__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__qc_release_releasecertificate__review_flow__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasecertificate__review_flow__one_line'),
        ),
        iki.AddIndex(
            model_name='certificateofanalysis',
            index=iki.GinIndex(fields=['digest'], name='digest_trgm_a1bc6551339f564939', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='certificateofanalysis',
            index=iki.GinIndex(fields=['review_procedure'], name='review_pro_trgm_a4e52164be9ec9', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='certificateofanalysis',
            index=iki.GinIndex(fields=['review_flow'], name='review_flo_trgm_eb11a066d97c92', opclasses=['gin_trgm_ops']),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.Q(('lot_revision__gte', 1)), name='iki__qc_release_certificateofanalysis__lot_revision__min'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('digest'), 1), name='iki__qc_release_certificateofanalysis__digest__not_empty'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.Q(('digest__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_certificateofanalysis__digest__one_line'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_procedure'), 1), name='iki__qc_release_certificateofanalysis__review_proce__10b3f2289a'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_procedure__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_certificateofanalysis__review_proce__9695fb6436'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('review_flow'), 1), name='iki__qc_release_certificateofanalysis__review_flow__not_empty'),
        ),
        iki.AddConstraint(
            model_name='certificateofanalysis',
            constraint=iki.CheckConstraint(condition=iki.Q(('review_flow__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_certificateofanalysis__review_flow__one_line'),
        ),
        iki.AddIndex(
            model_name='releasetest',
            index=iki.GinIndex(fields=['test'], name='test_trgm_04427c9cc9613a49db81', opclasses=['gin_trgm_ops']),
        ),
        iki.AddIndex(
            model_name='releasetest',
            index=iki.GinIndex(iki.SearchVector(iki.Left('observation', 100000), config='simple'), name='observatio_fts_180411d5ceb23ac'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('test'), 1), name='iki__qc_release_releasetest__test__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('test__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__test__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('method'), 1), name='iki__qc_release_releasetest__method__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('method__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__method__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('kind__in', ['numeric', 'conforms'])), name='iki__qc_release_releasetest__kind__values'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('unit'), 1), name='iki__qc_release_releasetest__unit__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('unit__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__unit__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('lower'), 1), name='iki__qc_release_releasetest__lower__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__lower__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('lower__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__qc_release_releasetest__lower__pattern'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('upper'), 1), name='iki__qc_release_releasetest__upper__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__upper__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('upper__regex', '^(?:^-?(0|[1-9][0-9]{0,8})([.][0-9]{1,6})?$)$')), name='iki__qc_release_releasetest__upper__pattern'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('rounding__in', ['limit_places', 'unrounded'])), name='iki__qc_release_releasetest__rounding__values'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('acceptance'), 1), name='iki__qc_release_releasetest__acceptance__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('acceptance__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__acceptance__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('value__gt', float('-inf')), ('value__lt', float('inf'))), name='iki__qc_release_releasetest__value__finite'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('reported'), 1), name='iki__qc_release_releasetest__reported__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('reported__regex', '[\\r\\n]'), negated=True), name='iki__qc_release_releasetest__reported__one_line'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('result__in', ['conforms', 'does_not_conform'])), name='iki__qc_release_releasetest__result__values'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.GreaterThanOrEqual(iki.Length('observation'), 1), name='iki__qc_release_releasetest__observation__not_empty'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.LessThanOrEqual(iki.Length('observation'), 2000), name='iki__qc_release_releasetest__observation__max_length'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('outcome__in', ['pass', 'oos'])), name='iki__qc_release_releasetest__outcome__values'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('sequence__gte', 1)), name='iki__qc_release_releasetest__sequence__min'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('purpose__in', ['reportable', 'investigational'])), name='iki__qc_release_releasetest__purpose__values'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('investigation_revision__gte', 1)), name='iki__qc_release_releasetest__investigation_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasetest',
            constraint=iki.CheckConstraint(condition=iki.Q(('evidence_revision__gte', 1)), name='iki__qc_release_releasetest__evidence_revision__min'),
        ),
        iki.AddConstraint(
            model_name='releasecertificate_analysts',
            constraint=iki.CheckConstraint(condition=iki.Q(('position__lt', 250)), name='iki__qc_release_releasecertificate__analysts__posit__3515a7a778'),
        ),
    ]
