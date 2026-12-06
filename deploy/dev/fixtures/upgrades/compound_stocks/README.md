# Compound stocks 1.1.0, with a deliberate defect (release exercise fixture)

**A test fixture. Never install it in a deployment.** It lives under `deploy/dev/fixtures`,
which only a test build (`iki deploy build --test-only`) accepts.

1.1.0 adds each stock's molar concentration, and its data migration (`0002`) fills it from
the mass concentration and molecular weight. The migration leaves out the factor of 1000
between mol/L and mmol/L, so every value is a thousand times too low: a 10 mM stock of
imatinib mesylate (5.897 mg/mL, 589.7 g/mol) reads 0.01 mmol/L. The release exercise
(`deploy/dev/release-exercise.sh`) upgrades 1.0.0 to this version, finds the defect, and
recovers 1.0.0 from the recovery point the upgrade started from.
