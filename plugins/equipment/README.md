# Equipment service

Instrument and Booking share a calendar with the instrument's service and calibration history.
The calendar shows bookings by instrument, project or person, a month at a time. A booking
is on each day it covers, so an overnight run is on both days, and one that started last
month is on the days it runs into this one. Project members can open a booking from the
calendar. Instrument maintenance and use are recorded alongside it.

Equipment needs only `iki/lab_roles`. A lab can book and service its instruments without
installing requests or any results plugin. The calendar's sections on a project's page and
each person's home appear only once there are bookings to show there.

## Book time for someone else

A core's coordinator can book an instrument for the analyst who'll run it. Set
**Booked for** to the analyst and **For** to the record the time is for, such as
the request it runs. Leave **Booked for** empty to book the time for yourself.

- **Your bookings** on each person's home lists the time booked for them,
  whoever booked it. **Bookings you made for others** lists the time they booked
  for other people, with whom each is for.
- When an instrument is put on hold, the person a booking is for and the
  person who booked it are both told, until the booking ends.
- A cancelled booking is kept but frees its time, so another booking can take
  it. Calendars leave cancelled bookings out until **Show cancelled** is on, and
  then show them struck through and labelled Cancelled. A cancelled booking
  tells no one when its instrument is put on hold.
- A booking can name only records its project may use, such as a request sent
  to the core. Its calendar names that record only to people who can read it. The
  record's **Lineage** lists the bookings that name it, as far as the reader can
  read them.

A project's Admin chooses how its new appointments' evidence is signed under
**Project settings → Starters → Equipment service**, and how its impact cases'
dispositions are signed under **Calibration impacts**, and assigns the roles
each needs; an Org Admin can set the deployment's default for projects that
haven't chosen. Until one or the other is chosen, the project can't schedule
service or open impact cases. Each appointment and case keeps the procedure
and flow chosen when it was created, whatever is chosen later
([ADR 0302](../../docs/adr/0302-a-project-chooses-each-types-review-procedure-and-the-server-pins-it.md)).
In Research the engineer who performed the work signs it. In Regulated QC that
engineer signs submission, an independent person with `iki/equipment.reviewer`
signs review, and a third person with `iki/equipment.qa` signs release. To
correct a Submitted or Reviewed appointment, sign its return to Scheduled with
a reason. Then edit the appointment and start its review again.

## Service and use

A new instrument is due for calibration. An instrument outside the calibration
program is set to **Not required** by an Engineer or QA, who says why. That's one
no method relies on the measurements of, such as a vortex mixer, or a centrifuge
whose speed and temperature no method sets. A balance a result relies on stays in
the program: it's calibrated at its interval as well as checked before use (21 CFR
211.160(b)(4), USP <1251>). An instrument outside the program is still booked and
serviced, and its schedule says no calibration is due.

1. On the appointment, record the time, performer, outcome and original
   report: a PDF certificate, the instrument's text or CSV export, a workbook,
   or a scan or photo of a signed paper record. For a passing calibration,
   enter when the next check is due. Choose calibration intervals based on the
   written program, the instrument and the measurement requirements. Completed
   maintenance gives a next due time when its procedure sets an interval, and
   is otherwise done once it's signed. [NIST calibration interval guidance][nist-interval]
2. Use the instrument's Service schedule tab to see upcoming and overdue work.
   Its status uses the latest observed outcome, signed evidence, expiration
   time and the Instrument's own service and calibration states.
3. When a measurement is recorded, run **Record instrument use** from the
   instrument. Select the measured record, the instrument's latest signed
   calibration before the measurement and the measurement timestamp with a
   time zone. Iki checks the match and pins the result and calibration
   revisions. A passing calibration whose validity includes the measurement
   covers it. A use measured after a signed failed calibration is recorded as
   **not covered**, with why ("Plate reader 2 failed calibration on
   2026-03-01."), and the same run opens the result's impact case. While the
   instrument is marked Failed, no passing calibration before it covers a use:
   it's recorded as not covered, and tracing the failure once it's signed opens
   its case. The Instrument evidence tab
   shows that evidence on the instrument, and on the measured record's page,
   whatever its type: a QC deliverable, an assay result or a sample. A record
   no instrument use names has no such tab.
   For an identity-bearing measured record, the immutable record UUID still
   identifies the exact project record the run read.

Each instrument's service history is specific to its project. The same lab
roles govern both the existing Instrument states and the signed appointment's
performance requirements.

## Take an instrument out of service

An instrument that's broken, being repaired or failing its system suitability is put
on hold, with why: "Pump pressure ripple 4 %; system suitability failed, tailing 2.3
against ≤ 2.0." An analyst, an Engineer or Equipment QA (`iki/equipment.qa`) puts it on
hold from its page, and no one can book it until the hold is lifted: a new booking is
refused, naming the reason, and so is moving a booking onto it. Equipment QA's hold is
lifted only by Equipment QA; an analyst's or an Engineer's by an Engineer or Equipment
QA, who says why, such as "Pump seals replaced; system suitability passed." A hold
isn't a service state: **Retired** stays one, and a held instrument keeps its
calibration state.
[Holds](../../docs/adr/0321-a-hold-says-who-sets-it-who-lifts-it-and-what-it-stops.md)

## Investigate a failed calibration

1. At discovery, put the Instrument on hold. Preserve the as-found
   observation as an out-of-tolerance service record. In **Review measurements
   from**, enter the earliest plausible onset, using the most recent
   documented known-good check when the onset is uncertain. Explain the window
   and the immediate response, then finish the required signatures.
2. Set the Instrument's **Calibration** state to **Failed**. Its Service
   schedule tab shows this flag and the as-found outcome. From that tab, run
   **Trace failed calibrations**. Include the signed calibration history,
   uses and prior impacts for this instrument. The action opens one case for
   each result with a use at or after the suspected onset and before the next
   signed passing calibration, from the result's first use in that window. A
   result that already has a case for the failure gets no second: the trace
   finds it, opened by a use, a trace or Equipment QA, and leaves it as it is. Until a
   recovery is available, the window stays
   open. The run's log says, for each failure, the interval it reviewed, how
   many of the selected uses fell in it, and whether no recovery bounded it.
   Only the selected uses are checked: trace late evidence again. For a large
   history, select uses in batches and include the complete calibration
   history in each batch.
3. Open the **Calibration impact** tab, on the failed service record or on
   an affected result's own page, to review the results that need a
   disposition. A new case is pending review. Give each case a reasoned
   disposition of Unaffected, Repeat required or Invalidated. Research needs
   a sign-off by QA who didn't open or assess the case. Regulated QC uses
   engineer submission, independent review and independent QA release. The
   case keeps the original result, its signed revision and the failing report
   available for verification.
4. For a result measured on the instrument with no use recorded, such as a
   plate the bench logbook shows was read on it, Equipment QA runs **Open an
   impact case** from the failed service record. Select the affected result,
   give when it was measured and say why it was affected, citing the
   evidence. The case is marked as opened manually, with its opener and the
   reason, and follows the same disposition, signatures and independence as a
   traced case: its opener can't sign it off, review it or release it.
   Only people with the Equipment QA role can open one.
5. If a result had already been delivered, QA communicates the disposition
   to the recipient through its quality process. The scope of a trace is
   the linked uses that were visible to its launcher in the instrument's
   project. Open a case for each untracked measurement, and reconcile any
   other projects that used the equipment, before closing the investigation.

Facilities that open impact cases automatically when an engineer sets the
failure flag can adapt the
[calibration tracing example](../../examples/plugins/calibration_tracing/README.md).
Its trigger runs this plugin's own **Trace failed calibrations**, so both routes
trace with the same validated calculation.

The lab controls its return-to-service decision. Record and sign the passing
check, then update the instrument's service and calibration states. The
signed service reports and impact cases remain independently accessible.
[21 CFR 211.160(b)(4)][cfr]

## Example evidence

The archived certificate for **NIST SRM 930e**, Glass Filters for
Spectrophotometry, shows a public optical reference with wavelength and
maximum spectral bandpass pairs. Table 1a includes 440.0 nm with a 2.2 nm
maximum bandpass and 546.1 nm with a 6.5 nm maximum bandpass. The certificate's
expanded uncertainties describe the reference material. Use the local
procedure for the instrument's acceptance limits and its next due time.
The guide and tests use synthetic instrument-specific schedules, records and
outcomes. [NIST SRM 930e archival certificate, Table 1a][srm]

A starter would need the lab's instruments, written procedures, service dates
and authorized engineers. Site administrators set those up using the existing
instrument catalog, the review setting and the role grants.

[cfr]: https://www.govinfo.gov/content/pkg/CFR-2024-title21-vol4/xhtml/CFR-2024-title21-vol4-sec211-160.html
[nist-interval]: https://www.nist.gov/calibrations/recommended-calibration-interval
[srm]: https://tsapps.nist.gov/srmext/certificates/archives/930e.pdf
