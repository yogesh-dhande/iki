"""Register published modified strands and preserve their duplex chemistry."""

import re

import pytest
import yaml
from deploy.dev import sso
from deploy.dev.journeys.lab import ROOT, Lab, SignIn, step, tab
from playwright.sync_api import expect

OLIGO = "iki/oligo."


def test_published_gapmer_and_sirna_keep_their_modifications_and_masses(
    lab: Lab, sign_in: SignIn
) -> None:
    project = lab.project("Published oligonucleotide records")
    author = lab.api("alice")
    fixtures = ROOT / "plugins" / "oligo" / "tests" / "oligos.yaml"
    with fixtures.open() as source:
        helms = {
            row["name"]: row["params"]["helm"]
            for row in yaml.safe_load_all(source)
            if row["name"] in {"patisiran_sense_strand", "patisiran_antisense_strand"}
        }
    examples = {
        "Inotersen": (
            sso.INOTERSEN,
            {"2′-O-Methoxyethylribose (10)", "5-Methylcytosine (5)", "Phosphorothioate (19)"},
        ),
        "Patisiran sense": (helms["patisiran_sense_strand"], {"2′-O-Methylribose (9)"}),
        "Patisiran antisense": (helms["patisiran_antisense_strand"], {"2′-O-Methylribose (2)"}),
    }

    strands: dict[str, str] = {}
    for name, (helm, modifications) in examples.items():
        with step(f"Alice registers {name} and reads back its HELM and modifications"):
            run = sso.launch(
                author,
                project,
                OLIGO + "register_oligonucleotide",
                {},
                {"helm": helm, "name": name},
                within=360,
            )
            [effect] = [
                item for item in run["effects"] if item["type"] == OLIGO + "Oligonucleotide"
            ]
            strand = sso.record(author, effect["entity"])
            assert strand["values"]["helm"] == helm
            assert set(strand["values"]["modifications"]) == modifications
            strands[name] = strand["id"]

    with step("Alice registers the Patisiran duplex from the two stored strands"):
        run = sso.launch(
            author,
            project,
            OLIGO + "register_duplex",
            {"sense": strands["Patisiran sense"], "antisense": strands["Patisiran antisense"]},
            {"name": "Patisiran duplex"},
            within=360,
        )
        [effect] = [item for item in run["effects"] if item["type"] == OLIGO + "Duplex"]
        duplex = sso.record(author, effect["entity"])
        values = duplex["values"]
        assert values["duplex_length"] == 19
        assert values["mismatches"] == 0
        for role in ("sense", "antisense"):
            assert values[f"{role}_overhang_3"] == 2
            assert values[f"{role}_overhang_5"] == 0

    alice = sign_in("alice", project)
    with step("The duplex shows two 3′ overhangs and distinguishes the two molecular weights"):
        page = alice.record(duplex["hrid"])
        mass = re.compile(r"([\d,.]+)\s+(kDa|Da|g/mol)\b")
        # EMA Onpattro assessment report, Table 1, p. 18. Values are rounded to 1 Da.
        # https://www.ema.europa.eu/en/documents/assessment-report/onpattro-epar-public-assessment-report_en.pdf#page=18
        for field, label, published in (
            ("molecular_weight", "Molecular weight (free acid)", 13424),
            ("molecular_weight_sodium", "Molecular weight (sodium salt)", 14304),
        ):
            assert values[field] == pytest.approx(published, abs=0.5)
            term = page.get_by_role("term").filter(
                has=page.get_by_role("button", name=f"About {label}", exact=True)
            )
            definition = term.locator("xpath=following-sibling::dd[1]")
            expect(definition).to_contain_text(mass)
            shown = mass.search(definition.inner_text())
            assert shown is not None
            weight, unit = shown.groups()
            daltons = float(weight.replace(",", "")) * (1000 if unit == "kDa" else 1)
            assert daltons == pytest.approx(published, abs=0.5)
        pairing = tab(alice, duplex["hrid"], "Pairing")
        expect(pairing.get_by_text(re.compile(r"^19 base pairs, no mismatches\."))).to_contain_text(
            "Sense strand: 0-nucleotide 5′ and 2-nucleotide 3′ overhang. "
            "Antisense strand: 0-nucleotide 5′ and 2-nucleotide 3′ overhang."
        )
