# Stability studies

A project designs a stability study for one material and lot, schedules draws
from assigned storage tubes, and reviews each test. The study's **Schedule** tab
shows the window, assigned tube and planned amount for each pull. **Trend**
shows the released or signed-off measurements for each condition, test and
method, in their recorded reporting units, against their shelf-life criteria.
A study is tested against its material's shelf-life specification, `iki/qc`'s,
approved and published by QA as a release specification is. A result outside its
criterion opens an out-of-specification investigation, which **Investigations**
lists
([ADR 0319](../../docs/adr/0319-stability-is-tested-against-its-shelf-life-specification.md)).

## Configure the workflow

Install the plugin with Lots, Inventory, Lab roles and QC (`iki/qc`), and bind
`iki/qc.qc-tools` and `iki/stability.stability-tools` to backend templates under
**Compute**. Release testing (`iki/qc_release`) isn't needed. Measurements are reviewed
under core's result review (`iki/core.result_review@1`). A project's Admin applies
the **Stability study** starter (`iki/stability.stability_study`) in **Project
settings → Starters** to choose Research (suggested) or Regulated QC, and grants
the shared lab roles to its members there. Research needs a reviewer; Regulated
QC also needs an analyst and QA, three different signers. An Org Admin can
instead set the deployment's default in Admin → Review procedures, with a
reason, for every project that hasn't chosen. Until one of them chooses, a study
can't be created: it's refused with 409 `procedure_not_chosen`. A study is
pinned to the choice as it's created, and its measurements and investigations
follow it, so a later
choice applies to studies created after it
([ADR 0305](../../docs/adr/0305-a-type-is-a-kind-of-work-not-a-review-procedure.md)).

- A **Coordinator** is named on the study and its pulls, makes each draw and
  reconciles late or missed pulls. Give the shared Coordinator role to whoever
  does it.
- An **Analyst** records the measurements and submits Regulated QC results.
- A **Reviewer** signs off a Research result or independently reviews a
  Regulated QC result. Neither may have recorded or edited it.
- **Sample and result QA** releases the reviewed Regulated QC result. QA, the
  reviewer and the submitting analyst are separate people. A record's creator
  and editors cannot independently review or release it in the same cycle.
  QA also approves the shelf-life specification.

A measurement is signed only once its pull is reconciled and its test report is
attached.

The amount service checks the assigned tube's lot. A coordinator sampling
quarantined material also needs the lot plugin's QA role to use **QA sampling**.
A hold or expiry continues to refuse withdrawals. Establish the status and
permissions of study material when planning the windows.

## Specify the shelf life

A study's tests are the criteria of its material's shelf-life specification, which
may differ from release's (ICH Q6A §2.3). Create an `iki/qc` **Specification
schedule** for the material with the context `Shelf life` and **Acceptance criteria for**
`shelf_life` (or `release_and_shelf_life`, where one specification serves both), and a **Specification
version** in it with an effective date on or before the study's start, its
controlled source and one criterion per test, each with its method and revision, its
kind, and a numeric one's unit and limits as the specification states them. QA signs
**Approved for publication**, and **Publish an approved specification version** puts
it in force ([iki/qc](../qc/README.md)). A Research study may go without one, as a
formulation screen does before there's a specification: its measurements then keep
their values and no outcome, and open no investigation. A Regulated QC study can't.

## Design, pull and test

1. Create a **Stability study**. Record the material, lot, protocol and revision,
   study start date, coordinator, conditions and time points. Each time point has
   a code, such as `M3`, counted from the start in calendar months, weeks or days.
   Plan each pull as an assignment: a condition, a time point and a replicate,
   with its stored tube and planned amount, by volume (µL, mL) or by mass (µg,
   mg) drawn at the tube's concentration. A tube may supply several time points
   within its assigned condition. Each other condition needs its own tube. That holds
   across studies too: each pull keeps its condition's set points as its **Storage**,
   such as `25 °C / 60% RH`, and the database refuses a pull of a tube at other storage
   whose planned exposure, from its study's start to the close of its window, overlaps
   another's. Two studies can share a tube at the same storage, and a tube can be stored
   another way once its last window at the first closes
   ([ADR 0327](../../docs/adr/0327-release-and-stability-evidence-agrees-with-what-was-tested.md)).
   Each test is **numeric**, with its reporting unit, or **conforms**, such as an
   appearance that matches its description or doesn't (ICH Q6A).
   - A full design plans every condition at every time point, and every test at
     every pull.
   - A reduced schedule plans only some. Under **Test plan** it lists which tests
     each condition and time point gets, such as a sterility test at the first and
     last time points only. Its **Design justification** says why and where the
     protocol justifies it. Scheduling refuses a reduced schedule without one.
   - A study is one lot, so it isn't an ICH Q1D design by itself. Q1D brackets or
     matrixes across lots, strengths or container sizes and fills, and it doesn't
     matrix across test attributes (Q1D §2.3 and §2.4). Iki doesn't lay out a Q1D
     design across studies. A lab running one plans each lot's study as the design
     assigns it, and its justification names the design. Under a time-point matrix,
     Q1D tests every combination at the initial and final time points, and at three
     or more time points, the initial one included, in the first 12 months (§2.4.2).
     Iki doesn't check those.

   Scheduling checks the material declared by the lot type against the material on
   the study. For a strain isolate, choose the same isolate lot as both the material
   and the lot. List the tests to run, each with its method and revision, its kind of
   result and a numeric test's reporting unit: `iki/qc`'s `Test`, the fields a
   specification's criteria and every measurement have too (ADR 0313). Name each test
   as the shelf-life specification does, with its criterion's method, revision and
   unit. A study tests the attributes susceptible to change, so it may list only some
   of the criteria (ICH Q1A(R2) §2.1.5 and §2.2.5). Use a new linked study record when the
   protocol changes.

2. In **Schedule**, run **Schedule stability pulls**, choosing the material's
   shelf-life **Specification**. The study pins the version in force on its start
   date, its revision and the criteria of its tests, and keeps them when a successor
   is published. Scheduling refuses a test the version doesn't have, or one whose
   method, kind or unit differs, and names the difference: `SEC-HPLC, ATM-0031 rev 3`
   in the study and `rev 4` in the specification is a different method. The run generates each
   planned pull with its due date and inclusive opening and closing dates, and
   the tests it gets. A month is a calendar-month anniversary. Shorter months use
   their last date, counting each month from the original start date. A week is
   seven days. A study's design and scheduled pulls stay in its record.
3. Open the assigned tube's **Amount** tab and choose **Draw**. Scan the tube,
   select the pull under **Used in**, take the planned amount, in its unit or as
   the volume it is at the tube's concentration, and choose the
   draw purpose allowed by the lot. Iki records the source lot, exact
   withdrawal, scan, actor and time. Each pull accepts one draw from its
   assigned tube and lot, so retrying a draw leaves the balance intact.
4. Enter the project calendar date recorded for the draw on the pull and set it to **Pulled**. Describe
   the deviation in **Window note** if it is early or late. If the window
   closed without a draw, set it to **Missed** and give the reason.
5. From the completed pull run **Record stability measurement** with a test
   the protocol plans for that pull and its observed value, or, for a conforming
   test, whether it conforms and what was seen. The value or conformance is kept as
   recorded. Against a specification, the run keeps the criterion's limits or
   requirement, rounds the value to the limits' last place (USP General Notices
   7.20) and records the outcome: 94.96% is reported as 95.0% and meets "NLT 95.0%",
   and 94.62% is 94.6%, out of specification. **Trend** plots numeric results and
   lists conforming ones. Attach the report. Sign it off
   in Research, or submit, independently review and release it in Regulated
   QC. A correction before final sign-off sends the submission back to Recorded.
   Open the study's **Trend** tab to compare the results over time. It places
   each result at its time point's days from the start, so time points in
   weeks and months share one axis, draws each criterion's limits as dashed
   lines and marks a result out of specification with a hollow diamond, so a
   result approaching its limit shows before it fails.

## Investigate a result out of specification

Recording a result outside its criterion, or one that doesn't conform, opens a
**Stability OOS investigation** (`STO`) in the same run: `iki/qc`'s investigation,
found in the study, of that measurement, observed by whoever recorded it (21 CFR
211.192, 211.166; [FDA guidance on investigating OOS results](https://www.fda.gov/media/158416/download)).
It's reviewed under the study's flow. The study's **Investigations** tab lists them,
open ones first, with each one's result and conclusion.

1. Open the investigation and set its **Investigator**, who holds the Analyst role.
   Neither the investigator nor whoever observed the result signs its review or
   release.
2. Write its **Testing plan** under the lab's procedure, such as inspecting the
   retained sample, and record the **Findings**.
3. Conclude it: **Confirmed**, the result stands; **Invalidated** by an assignable
   cause, with its **Evidence**; or **Inconclusive**, and the result stands (FDA OOS
   guidance §V). An invalidated result stays in the study, marked by its signed
   investigation. Sign it through the study's flow.

## Published design example

[Study design](../../examples/stability-study/study-design.yaml) includes the ICH Q1A(R2) general-case
long-term condition of 25 °C ± 2 °C and 60% RH ± 5% RH and the accelerated condition
of 40 °C ± 2 °C and 75% RH ± 5% RH. Its partial time-point sequence illustrates
the frequency in §§2.1.6–2.1.7.1. The example windows are synthetic. A lab supplies
its qualified protocol, test methods and assigned material.
[ICH Q1A(R2) guideline](https://database.ich.org/sites/default/files/Q1A%28R2%29%20Step4.pdf)

The dev seed and tests use an illustrative monoclonal antibody drug substance
([shelf-life fixture](../qc/tests/data/mab07-drug-substance-shelf-life.json)) stored
at 5 °C ± 3 °C, with accelerated testing at 25 °C ± 2 °C and 60% RH ± 5% RH, ICH
Q1A(R2) §2.1.7.2's conditions for a drug substance stored in a refrigerator.

Design decisions: [ADR 0193](../../docs/adr/0193-a-stability-pull-keeps-its-protocol-revision-and-ledger-draw.md),
[ADR 0243](../../docs/adr/0243-a-stability-protocol-plans-its-own-pulls.md),
[ADR 0319](../../docs/adr/0319-stability-is-tested-against-its-shelf-life-specification.md)
