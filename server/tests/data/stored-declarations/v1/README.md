# Stored declarations, format 1

These snapshots came from Iki at `21824faaa32633e8047bb8fef6d2011aaba77e39`,
before the writers emitted `format_version`. The current readers interpret
its absence as format 1 under ADR 0383.

- `ActionRun.spec` and `WorkflowRun.spec` came from launching the
  `acme/protein.weigh_and_align` workflow in the server's test deployment
  and reading the saved workflow and its first action from PostgreSQL.
  They're `action-run.spec.json` and `workflow-run.spec.json`.
- `manifest.json` and the plugin baseline came from the compiler and the
  deployment's baseline writer for a test plugin with one record type and
  a required, length-limited field. The baseline fixture is the saved
  `manifests` payload. The database keeps its revision alongside it.

Those writers spelled out every attribute. Since ADR 0413 they leave out
each attribute equal to its default, and the readers fill it in again. Both
layouts are format 1.

## Populated run specs

The populated specs came from Iki at
`4a36b67a91875191d48d177f2d6597e651c8b174`. Each one is the spec a run of the
action or workflow it names keeps, as the launch writes it:
`action_to_dict` of the action as `iki deploy build` compiles it, and for a
workflow run, `{"workflow": workflow_to_dict(...), "tiers": ...}` with each
step's action, its tier and its plugin's commit, that same commit. Prettier
formatted them, which leaves their JSON unchanged.

| Fixture                                             | Taken from                                | What it holds                                                    |
| --------------------------------------------------- | ----------------------------------------- | ---------------------------------------------------------------- |
| `action-run.apply_mutagenesis.spec.json`            | `iki/dna.apply_mutagenesis`               | params, creates, updates, metrics, software, an input's includes |
| `action-run.hold_withdrawn.spec.json`               | `iki/inventory.hold_withdrawn`            | holds, an input's `derived_from`                                 |
| `action-run.compute_descriptors.spec.json`          | `iki/small_molecule.compute_descriptors`  | keeps                                                            |
| `action-run.fetch_sequences.spec.json`              | `iki/dna.fetch_sequences`                 | secrets, network                                                 |
| `action-run.record_plasmid_verification.spec.json`  | `iki/plasmid.record_plasmid_verification` | checks, a file param                                             |
| `action-run.predict_structure.spec.json`            | the `hosted_models` example plugin        | apis, with a credential, jobs and a webhook                      |
| `workflow-run.translate_and_characterize.spec.json` | the `protein_translation` example plugin  | workflow params, tiers of first-party actions                    |
| `workflow-run.align_then_weigh.spec.json`           | `acme/protein`, the server's test plugin  | a step's conditions                                              |
| `workflow-run.review_then_weigh.spec.json`          | `acme/protein`, the server's test plugin  | a step's approval and needs                                      |

No product plugin declares a workflow or an outside API, so those come from
the example plugins and from the test plugin the earlier workflow snapshot
came from.

`test_stored_declarations.py` checks that every dataclass an action's or a
workflow's type hints reach is in one of these specs, apart from those it
lists with the reason no run spec can hold them. Add a spec, taken the same
way from a real action or workflow, when a new block can be in one. Every
spec here follows `run-spec/v1`.

Keep these snapshots when a new layout ships. Add fixtures for the new
layout and exercise both through the current readers.

The database stores the format marker beside each JSON payload. A database
row without a marker still uses format 1. The separate column keeps the
payload readable by an older server during a deployment or rollback.
