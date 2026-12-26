# Move your personal Iki's work to your lab's server

You've been working in Iki on your laptop: plasmid preps, an IL-6 ELISA,
notebook entries, signed records. Now you're joining a lab, and its institute
runs Iki on a server. A move takes every project from your laptop to the server,
along with its history:

- each record's revisions and files;
- the runs that made them and their electronic signatures;
- comments, the audit trail and notebook entries.

The sample project stays behind.

Iki moves the work in one signed move, one project at a time
([ADR 0380](../adr/0380-a-deployments-work-moves-project-by-project-under-one-signed-move.md)).
Your laptop's Iki is read-only from the moment the move starts until it ends,
so nothing written after its bundles is left behind.

In the commands below, the laptop is `http://localhost:8460`, and the server
is `https://iki.institute.example.org`.

## Before you start

- **On your laptop, you're the owner.** That makes you an Org Admin and the
  Admin of every project.
- **On the server, you need an Org Admin.** It's someone in the lab's IT or
  the Iki administrator. They import the move into a team they're a member
  of, such as the Ramirez lab's.
- **The server needs this release of Iki or a later one.** Iki refuses
  bundles from a release it doesn't know.
- **The server needs the plugins your records use.** Your laptop's Iki has
  every first-party plugin, so your plasmids, samples and assay results are
  records of those plugins' types. The server's deployment lists its plugins
  in its lock. If it lacks one your projects use, that project's plan names
  the plugin and the release to deploy first, and the project can't be
  applied until it's there.
- **Check the server's limits.** Each project bundle must fit the server's
  bundle limit both as uploaded and when expanded. Iki checks the expanded
  total including the manifest and signature as it writes the bundle.
  Nothing else in the bundle grows with your project: each file is listed on
  a line of its own, and each record's history goes a revision per line. One
  revision can take up to 64 MiB. If one is larger, the move reports the
  project, file, line, record and revision. The scan limit applies
  to each file in the bundle. Ask the administrator whether the server can
  scan your largest files before starting the move.
- **The command line.** You need the `iki` command line (`iki-cli`) and its
  Python SDK. Sign in to each Iki with the `admin` scope:

  ```bash
  python3 -c 'import iki; iki.login("http://localhost:8460", scopes=["read", "admin"])'
  ```

  The server's administrator signs in to the server in the same way.

## 1. Start the move on your laptop

```bash
export IKI_URL=http://localhost:8460
iki move start --reason "Joining the Ramirez lab at the institute" --to alex-move
```

Iki turns read-only mode on. Every page says why:

> This deployment's work is moving to another (move 0193a3f2-…, started by Alex
> Rivera)…

Then Iki writes a bundle of each project and signs the move's manifest with
your laptop's bundle key. The command waits until they're all written. It
saves the bundles in `alex-move`, beside `move.json` and its signature
`move.json.sig`.

The command also prints your laptop's deployment ID and key: copy both down.
The server's administrator needs them in step 2. Bundles name your laptop by
this ID, not by its name: every personal Iki is called `personal`, and the
ID tells them apart.

To read them again:

```bash
iki move status
```

Take the `alex-move` folder to the server's administrator, for example on the
institute's file share.

## 2. Trust your laptop's key on the server

The server imports a move only if it's signed by a key it trusts. Send the
administrator your deployment ID and key over a channel they trust, such as
a message from your institute account. A file anyone could edit won't do.
They compare it with the `source` in `move.json`.

On a server installed with the single-machine installer, the administrator
runs:

```bash
sudo python3 -IB install.py trust-bundle-key \
  6f1c2b9e-4d0a-4e8b-9a77-2c5d1e3f4a10=ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4
```

Iki restarts to read it. On a server installed with Helm, the key goes in the
chart's `bundles.trusted`, named by the same ID.

## 3. Import the move on the server

```bash
export IKI_URL=https://iki.institute.example.org
iki move import alex-move --team "Ramirez lab" --people-mapping people.csv
```

Iki checks three things first:

- the manifest's signature, against the key the server trusts for your laptop;
- that each bundle is the one the manifest names;
- that the move didn't come from the server itself.

Then it makes a project for each of your projects in the team, with the same
name. If the team already has a project by that name, give it another name,
by its slug on your laptop:

```bash
iki move import alex-move --team "Ramirez lab" --name il-6-elisa="IL-6 ELISA (Alex Rivera)"
```

Iki sends each bundle and plans its import. Nothing changes yet. The command
prints each project's plan:

- how many records are new, here already or in conflict;
- who the people are on the server;
- which files are carried and which exceed the server's scan limit, with
  their names, sizes and the limit;
- which references point to another project of the move. These arrive with
  the move and aren't missing.

**People.** On your laptop you signed in with a passkey, as
`alex@home.example.org`. Nobody verified that address. On the server you sign
in with the institute's single sign-on, as `arivera@example.org`. A reviewed
mapping file says which address can claim your records. Its first line is
`source,target`, then one line per person:

```csv
source,target
alex@home.example.org,arivera@example.org
```

The two addresses differ, so your records arrive under a placeholder. It
becomes your account when you first sign in with `arivera@example.org`
verified by the institute, or when the institute provisions you. If that
address already has an account on the server, Iki doesn't merge the two: the
placeholder keeps your records and signatures, and the address can't claim it
while it belongs to that account. So have the move applied before you get an
account there.

If the address you typed on your laptop already has an account on the server,
name it as both the source and the target. The mapping then confirms that the
account is yours.

One mapping covers every project of the move. A line can name someone only
some projects have.

Each plan says how each person was matched. Anyone who isn't matched becomes
a placeholder who can't sign in. To fix a line after you've seen the plans,
give the move the corrected mapping:

```bash
iki move people 0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41 --mapping people.csv
```

Iki plans every project that isn't applied again, and prints the new plans.

## 4. Review, then apply

Check the file warnings in each plan. The server can reuse a scan decision
for the same bytes. If your lab permits oversized files without a scan, the
plan explains that policy and Iki records each exception.

Open **Admin → Moves** on the server, or run `iki move status`. Review each
project's plan, then apply them all with the move's plan, which
`iki move import` printed:

```bash
iki move apply 0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41 \
  --plan 3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f \
  --reason "Alex Rivera joins the Ramirez lab"
```

If any plan changed since you reviewed it, nothing is applied. Review the
plans again, then apply with the new plan.

Iki applies the projects in order. Your plasmid preps go before the ELISA
whose standard refers to them. Each project is applied whole or not at all.
Projects that refer to each other are applied together, in one transaction.
On the server, each record shows where it came from. Its history and
signatures read as they did on your laptop, labelled as imported from
"Alex Rivera's personal Iki".

## 5. End the move on your laptop

Once every project is applied, save the server's receipt. It lists each
project with the bundle the server applied.

```bash
iki move receipt 0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41 --to receipt.json
```

Take `receipt.json` back to your laptop, and end the move there:

```bash
export IKI_URL=http://localhost:8460
iki move end 0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41 --receipt receipt.json \
  --reason "Everything is on the institute's Iki"
```

Your laptop's Iki leaves read-only mode. It keeps its copy of the work, and
its audit log records the move and its end.

## When something stops

- **A bundle didn't arrive, or the connection dropped.** Run
  `iki move retry MOVE alex-move` on the server. It sends what's missing and
  plans again whatever isn't applied. What's applied stays applied.
- **A file exceeds the server's scan limit.** For a blocked file, ask the
  administrator to provide scanning for files of that size. Run
  `iki move retry MOVE alex-move` and review the new plans before applying.
- **A project conflicts with something on the server.** Only that project
  stops, and so do the projects that refer to it. **Admin → Moves** says
  why. Fix the cause, for example by renaming a clashing record on the
  server, then run `iki move retry`, review the plans and apply again.
- **You're not moving after all.** Abandon the move on your laptop:

  ```bash
  iki move abandon 0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41 --reason "Staying in the Chen lab"
  ```

  Your laptop leaves read-only mode and keeps its work. On the server,
  `iki move abandon` discards the imports that weren't applied.

## With the API

The command line calls the API, so a script can make the same calls. Each
call needs an Org Admin and a token with the `admin` scope.

| Where       | Call                                                                                                                                                                                  |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Your laptop | `POST /moves`, `GET /moves/{id}`, `GET /moves/{id}/manifest`, `POST /moves/{id}/end`, `POST /moves/{id}/abandon`                                                                      |
| The server  | `POST /move-imports`, `GET /move-imports/{id}`, `POST /move-imports/{id}/apply`, `POST /move-imports/{id}/retry`, `GET /move-imports/{id}/receipt`, `POST /move-imports/{id}/abandon` |

`POST /move-imports` answers with each bundle's upload parts, as an upload
does. After each bundle is sent, complete its import with
`POST /imports/{id}/complete`.
