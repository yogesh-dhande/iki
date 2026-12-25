# 0394. An LTS line is supported for 24 months and upgrades directly to the next

- Status: Accepted
- Date: 2026-12-23
- Amends: [0016](0016-versioned-specs-compatibility-and-lts.md) (LTS
  lines), [0350](0350-deployment-preflight-checks-one-upgrade-hop.md)
  (supported upgrade hops) and
  [0004](0004-backend-stack-django.md) (when Iki moves to Django 6.2 LTS)
- Refines: [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md)
  (how long the plugin reader overlap lasts)

## Context

Labs that validate the software they run plan around long-term support
(LTS) lines ([ADR 0016](0016-versioned-specs-compatibility-and-lts.md)).
QA needs to know when a line's security fixes stop, how long it has to
validate the next line, and what that move involves. Other contracts are
measured in LTS lines: the plugin reader overlap of
[ADR 0383](0383-plugin-contracts-keep-their-meaning-across-releases.md),
the writer ABIs a host accepts, and the security policy's promise of fixes
for every supported line. The upgrade preflight of
[ADR 0350](0350-deployment-preflight-checks-one-upgrade-hop.md) decides
which hops are supported, so it has to know which hop takes a lab from one
line to the next.

## Decision

**A new LTS line each year.** Once a year a minor release starts a new LTS
line. The M1 release starts the first. A line's later releases are point
releases on its own branch. The release notes of a line's first release say
it is an LTS line and give the date its support ends.

**Each line is supported for 24 months from its first release.** Lines come
a year apart, so consecutive lines overlap by 12 months. At any time Iki
supports:

- the newest minor release, until the next minor release ships;
- every LTS line within 24 months of its first release. With a line each
  year, that is the newest line and, during its first 12 months, the line
  before it.

A lab on a supported line therefore always has at least 12 months, inside
both lines' support, to validate the next line and move to it.

**Point releases keep a line supported.** A point release on an LTS line
carries security fixes, and the dependency updates the line needs to stay
supported for its 24 months. Moving the first line from Django 6.1 to
Django 6.2 LTS is one; moving the installer to a k3s minor that is still
supported is another. A point release adds no features and keeps
everything its line supports: the plugin contracts of
[ADR 0383](0383-plugin-contracts-keep-their-meaning-across-releases.md),
the writer ABIs, the release anchor that plugins depend on
([ADR 0296](0296-plugin-migrations-use-ikis-operations-and-depend-on-release-anchors.md))
and the PostgreSQL majors of
[ADR 0359](0359-support-two-postgresql-majors.md). Its release notes and
qualification packet name every dependency it moves and why.

**The first line moves to Django 6.2 LTS in a point release.** M1 does not
wait for Django 6.2 LTS, expected in April 2027. If M1 ships first, the
first line starts on Django 6.1, and a point release moves it to 6.2 LTS
once Iki has qualified 6.2, well before Django 6.1's own security support
ends. The server stays pinned below 6.2 until that release. Plugin
migrations use Iki's operations rather than Django's, so the move leaves
them as they are. A later line moves Django the same way when its Django
release would stop being supported before the line does.

**One hop from an LTS line to the next.** A lab upgrades from any release
of a supported LTS line to the next LTS line without installing the minor
releases between them. It is one hop under
[ADR 0350](0350-deployment-preflight-checks-one-upgrade-hop.md): one
preflight, one verified recovery point and one approved migration. For that
to hold, every release between two lines keeps these rules:

- The next line's upgrade carries every anchor between the two lines. Its
  migration plan runs the core migrations, purges and plugin steps of each
  intervening minor release in anchor order, and leaves the database those
  releases would have left had they been installed in turn. Anchors are
  never removed or renamed, so a plugin migration that depends on an
  intervening anchor still resolves.
- A release finishes its data conversions in its migrations, or the next
  line's upgrade finishes them. No later release depends on work that an
  intervening release does only while it runs, such as a background
  backfill.
- The next line reads the records, run documents and plugin baselines the
  earlier line stored, as ADR 0383 requires for their lifetime. Plugin
  source in a form the next line retires is moved while the lab is still on
  the earlier line, as the overlap below allows.
- A migration backported to a point release of the earlier line also ships
  in the next line's point release published with it or after it. The
  preflight compares migration graphs, so it refuses a target that lacks a
  migration the source has applied, and the hop goes to a point release of
  the next line at least as new as the source's fixes.
- Each LTS line after the first is qualified with this hop. Its release
  gate rehearses an upgrade from the earlier line's newest point release,
  with plugins installed, through the preflight, the recovery point and the
  migration.

Every other jump over anchors keeps ADR 0350's rule and needs the final
release at each intervening anchor. A lab on an LTS line that wants a
release past the next line goes through the next line first, and the
preflight's `intermediates_required` names that line's release.

**How long the plugin reader overlap lasts.** ADR 0383 keeps a preceding
reader through the end of the first LTS line that ships its successor. That
line is supported for 24 months from its first release, so the preceding
reader stays available for at least 24 months after a lab can first install
a release that reads both. The next line may retire it. A lab on the line
before, which reads only the earlier form, upgrades directly to the line
that reads both, and has at least 12 months on it to move its plugins
before the line ends.

## Consequences

- Positive: QA validates a line once and knows its end date from the day it
  ships. A lab that upgrades once a year, or once every two years, never
  installs a release between lines.
- Positive: every window measured in LTS lines now has a length in months,
  so plugin authors and labs can plan against it.
- Negative: Iki maintains up to two LTS branches and the newest minor
  release at once, and backports each security fix to each of them.
- Negative: a point release that moves a dependency asks the lab for more
  verification than a security fix alone.
- Negative: every release between two lines is bound by the rules of the
  direct hop, and each new line's release gate includes the hop rehearsal.
- Each release anchor in `migration_api.json` says whether its minor
  release starts an LTS line, and never changes once released. The server
  image carries the table, the signed release manifest lists the lines as
  `lts_lines`, and release CI refuses a manifest whose image lists other
  lines. The preflight's version path admits the LTS hop from that list
  alone, and the installer refuses a package whose build and manifest
  disagree ([Preflight an Iki upgrade](../upgrade-preflight.md)). The M1
  release marks its own anchor as starting the first line.

## Alternatives considered

- **Longer lines, such as three or five years.** More lines would be
  supported at once, each fix backported to more branches, and each line
  would outlive more of its dependencies' own support, so its point
  releases would move more of them.
- **Upgrading through every minor release between lines.** A lab that
  validates each release it installs would validate every one between two
  lines, and take an outage for each.
- **Backporting features to LTS lines.** It would change what QA validated
  within a line, which is what a line is for.
