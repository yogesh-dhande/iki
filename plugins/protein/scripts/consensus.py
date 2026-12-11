"""Register the consensus from an alignment."""

import iki_action as iki

from iki_runtime.consensus import ConsensusError, consensus

if __name__ == "__main__":
    iki.main(
        {
            "nucleotide": lambda run: consensus(run, "nucleotide"),
            "protein": lambda run: consensus(run, "protein"),
        },
        refuse=ConsensusError,
    )
