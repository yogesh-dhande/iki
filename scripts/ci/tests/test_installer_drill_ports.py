"""The installer's loopback services share the host with every parallel guest."""

import random
import socket
import subprocess
from pathlib import Path

import pytest
from installer_drill_ports import allocate

SERVICES = Path(__file__).resolve().parents[1] / "installer-drill-services.sh"


def test_all_listeners_fit_together() -> None:
    # Draw from overlapping ranges, including repeated candidates and a derived listener.
    for seed in range(200):
        rng = random.Random(seed)  # noqa: S311 - reproducible port candidates
        candidates = [47303, 57303, 47303, 65535, *rng.choices(range(12000, 12050), k=500)]
        ports = allocate(candidates)
        listeners = list(ports.values())
        grpc = ("master", "volume", "filer", "http-first", "http-second")
        listeners.extend(ports[name] + 10000 for name in grpc)
        assert max(listeners) <= 65535
        assert len(set(listeners)) == len(listeners)


def test_busy_grpc_port_rules_out_its_base() -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        port = busy.getsockname()[1]
        with pytest.raises(RuntimeError, match="master"):
            allocate([port - 10000])


def test_second_gateway_timeout_stops_with_its_log(tmp_path: Path) -> None:
    result = subprocess.run(  # noqa: S603 - the drill with stand-ins for the two gateways
        [  # noqa: S607
            "bash",
            "-euc",
            """
source "$0"
bind=127.0.0.1 host=10.0.2.2
declare -A ports=([master]=12000 [volume]=12001 [filer]=47303 [http-first]=12002
                  [http-second]=12003 [https-first]=43481 [https-second]=57303)
service_certificate() { mkdir -p "$1"; }
openssl() { echo fixture; }
docker() {
  if [[ $1 == logs ]]; then echo "last lines of $4: address already in use"; fi
}
curl() { echo attempt >> probes; [[ "$*" == *43481* ]]; }
sleep() { :; }
run_store drill-store fixture "$PWD/store"
echo booting
""",
            SERVICES,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 1
    assert "booting" not in result.stdout
    assert "second S3 gateway on 57303" in result.stderr
    assert "last lines of drill-store: address already in use" in result.stderr
    assert len((tmp_path / "probes").read_text().splitlines()) == 61
