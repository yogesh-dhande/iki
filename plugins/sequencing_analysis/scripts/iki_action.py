"""Iki's action helper: what an action's command reads, and what it writes (ADR 0287).

A command reads its run from ``$IKI_INPUT`` (run-input/v1) and writes what it changes to
``$IKI_OUTPUT`` (run-output/v1). This module does both, and says why a run failed the way
Iki shows it::

    import iki_action as iki


    def store(run: iki.Run) -> iki.Output:
        sample = run.input("sample")
        out = run.output()
        if not sample["values"].get("storage"):
            out.update("sample", sample, {"storage": run.params["location"]})
        return out


    if __name__ == "__main__":
        iki.main(store)

Keep it a vendored copy, unchanged, beside your scripts: ``iki plugin vendor .`` writes the
version your Iki's CLI has, and ``iki plugin validate`` refuses a copy that isn't a
published version. It uses only Python's standard library (3.8 and later), so it runs in
any image, Iki's or one a lab brings (CRISPResso2, Cell Ranger).

What a run gives, a :class:`Run` and its :class:`Entity` objects, are still the JSON's
dicts: ``run["params"]`` and ``entity["values"]`` read as they always did, with names for
what most commands read beside them. None of the names hides a dict's own method, so code
that walks the JSON as dicts walks these too.

An input too large to hold at once, such as 100,000 compounds each with its Molfile, is
read a record at a time: name it in ``main(..., streamed=("compounds",))`` and read it
with ``run.stream("compounds")``.

A digest a command states of a JSON value is ``iki.digest(value)``: the SHA-256 of its
canonical JSON (RFC 8785), the JSON Iki signs, so a reader with any RFC 8785
implementation works out the same digest from the value.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    NoReturn,
    Optional,
    TextIO,
    Tuple,
    Type,
    Union,
)

#: This helper's version. A new one is published with Iki when what it does changes; the
#: run input and output it reads and writes are v1.
VERSION = "1.4.0"
API_VERSION = "iki/v1"
#: The most output.json may hold, as the worker reads it; larger results go in files.
MAX_OUTPUT_BYTES = 2_500_000
#: The most messages and metrics a run keeps.
MAX_MESSAGES = 100
MAX_METRICS = 100
#: The most of a message, or of the reason a run failed, that a run keeps.
MAX_TEXT = 2000
#: How much of a run input a streamed read holds at once, in characters.
CHUNK = 1 << 20

__all__ = [
    "API_VERSION",
    "MAX_MESSAGES",
    "MAX_METRICS",
    "MAX_OUTPUT_BYTES",
    "MAX_TEXT",
    "VERSION",
    "Entity",
    "NotCanonical",
    "Output",
    "OutsideRecordNotFound",
    "OutsideServiceUnavailable",
    "Refused",
    "Run",
    "canonical",
    "cpus",
    "digest",
    "entry",
    "fail",
    "is_a",
    "main",
    "progress",
    "read",
    "ref",
    "write",
]


_CGROUP = Path("/sys/fs/cgroup")
_SELF_CGROUP = Path("/proc/self/cgroup")


def _quota_cpus() -> Iterator[int]:
    """The CPU quotas visible to this process, including those of parent cgroups."""
    try:
        memberships = _SELF_CGROUP.read_text(encoding="utf-8").splitlines()
    except OSError:
        memberships = []
    roots = {_CGROUP: Path()}
    for membership in memberships:
        parts = membership.split(":", 2)
        if len(parts) != 3:
            continue
        _, controllers, name = parts
        relative = Path(name.lstrip("/"))
        if ".." in relative.parts:
            continue
        if not controllers:
            roots[_CGROUP] = relative
        elif "cpu" in controllers.split(","):
            for mount in (controllers, "cpu", "cpu,cpuacct"):
                roots[_CGROUP / mount] = relative

    for root, relative in roots.items():
        for group in (relative, *relative.parents):
            directory = root / group
            try:
                if root == _CGROUP:
                    quota, period = (directory / "cpu.max").read_text(encoding="ascii").split()
                else:
                    quota = (directory / "cpu.cfs_quota_us").read_text(encoding="ascii")
                    period = (directory / "cpu.cfs_period_us").read_text(encoding="ascii")
                limit, interval = int(quota), int(period)
            except (OSError, ValueError):
                continue
            if limit > 0 and interval > 0:
                yield max(1, limit // interval)


def cpus() -> int:
    """How many CPU threads an action can use, at least one even for a fractional CPU.

    Uses the worker's allocation, CPU affinity and visible cgroup quotas. Without a
    worker, the process's own limits still apply.
    """
    available = os.cpu_count() or 1
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        with suppress(OSError):
            available = len(affinity(0))
    try:
        allocated = int(os.environ.get("IKI_CPUS", ""))
    except ValueError:
        allocated = 0
    if allocated > 0:
        available = min(available, allocated)
    return max(1, min(available, min(_quota_cpus(), default=available)))


class Refused(Exception):  # noqa: N818 - reads as "the run is refused"
    """What keeps a run from doing what it was asked, said as the run's page shows it.

    Raise it anywhere under :func:`main`: it prints the reason as the run's ``::error``
    line and fails the attempt, writing nothing."""


class OutsideRecordNotFound(Refused):
    """The outside database has no record for the requested identifier."""

    def __init__(self, service: str, reason: str) -> None:
        super().__init__(reason)
        self.service = service


class OutsideServiceUnavailable(Refused):
    """The outside service couldn't answer. The same request may work later."""

    def __init__(self, service: str) -> None:
        super().__init__(f"{service} isn't answering right now. Try again in a few minutes.")
        self.service = service


class Entity(Dict[str, Any]):
    """An input entity, or one an input includes, as the run input gives it: the dict,
    with names for what commands read most."""

    @property
    def id(self) -> str:
        """Its project record's ID."""
        return str(self["id"])

    @property
    def hrid(self) -> str:
        return str(self["hrid"])

    @property
    def type(self) -> str:
        """Its own type, qualified, such as ``iki/protein.Protein``."""
        return str(self["type"])

    @property
    def types(self) -> List[str]:
        """Its type and every type it extends, nearest first, ending ``iki/core.Entity``."""
        return list(self["types"])

    @property
    def revision(self) -> int:
        return int(self["revision"])

    @property
    def ref(self) -> str:
        """What a reference field takes to name it: its registry entry if it's
        registered, or else its record."""
        return ref(self)

    def is_a(self, type: str) -> bool:
        """Whether it's of ``type``, or of a type that extends it."""
        return is_a(self, type)

    def included(self, field: str) -> List[Entity]:
        """The entities its reference ``field`` names, when the input includes them: one
        for a reference, a list's in order, none when it's empty."""
        return [_entity(e) for e in (self.get("included") or {}).get(field, [])]


def _entity(given: Mapping[str, Any]) -> Entity:
    return given if isinstance(given, Entity) else Entity(given)


def is_a(entity: Mapping[str, Any], type: str) -> bool:
    """Whether ``entity`` (an input's, or one it includes) is of ``type``, or of a type
    that extends it: a lab's own subtype of a protein is a protein. Compare types this way,
    never by ``entity["type"] ==``."""
    return type in entity["types"]


def ref(entity: Mapping[str, Any]) -> str:
    """What a reference field takes to name ``entity``: its registry entry's ID if it's
    registered, or else its record's."""
    return str(entity.get("entry_id") or entity["id"])


def entry(type: str, **identity: Any) -> Dict[str, Any]:
    """What a reference field takes to name the registry entry of ``type`` whose identity is
    ``identity``, such as ``entry("iki/oligo.Monomer", polymer_type="RNA", symbol="dR")``:
    Iki finds it as it writes the results, and fails them if it isn't registered
    (ADR 0324). Give each of the type's identity's fields, and no others."""
    return {"$entry": {"type": type, "values": dict(identity)}}


class Run(Dict[str, Any]):
    """The run input: the run, its params and its inputs at the revisions it was launched
    on. Read it with :func:`read`."""

    def __init__(
        self,
        given: Mapping[str, Any],
        source: Optional[Path] = None,
        streamed: Iterable[str] = (),
    ) -> None:
        super().__init__(given)
        inputs = self.get("inputs") or {}
        self["inputs"] = {name: [_entity(e) for e in items] for name, items in inputs.items()}
        self._source = source
        self._streamed = frozenset(streamed)

    @property
    def id(self) -> str:
        return str(self["run"]["id"])

    @property
    def hrid(self) -> str:
        return str(self["run"]["hrid"])

    @property
    def attempt(self) -> int:
        return int(self["run"]["attempt"])

    @property
    def action(self) -> str:
        """The action's qualified name, such as ``iki/protein.compute_properties``."""
        return str(self["run"]["action"])

    @property
    def plugin(self) -> str:
        """The plugin's name, such as ``iki/protein``."""
        return str(self["run"]["plugin"]["name"])

    @property
    def project(self) -> str:
        return str(self["run"]["project"])

    @property
    def seed(self) -> Optional[int]:
        seed = self["run"].get("seed")
        return None if seed is None else int(seed)

    @property
    def params(self) -> Dict[str, Any]:
        params: Dict[str, Any] = self.get("params") or {}
        return params

    @property
    def settings(self) -> Dict[str, Any]:
        """The plugin's settings, as the deployment set them when the run was launched."""
        settings: Dict[str, Any] = self.get("settings") or {}
        return settings

    def inputs(self, name: str) -> List[Entity]:
        """The entities given as input ``name``: none if it was given none."""
        items: List[Entity] = self["inputs"].get(name, [])
        return items

    def stream(self, name: str) -> Iterator[Entity]:
        """The entities given as input ``name``, one at a time. For an input :func:`read`
        was told to stream, each is read from the run input as it's reached and let go
        after, so the run never holds them all; for any other, they're its
        :meth:`inputs`."""
        if name not in self._streamed or self._source is None:
            yield from self.inputs(name)
            return
        with self._source.open(encoding="utf-8") as source:
            for given, record in _walk(source, self._streamed, {}):
                if given == name:
                    yield _entity(record)

    def input(self, name: str) -> Entity:
        """The one entity given as input ``name``. Refuses the run if there isn't
        exactly one."""
        items = self.inputs(name)
        if len(items) != 1:
            raise Refused(f"The run needs one {name}; it was given {len(items)}.")
        return items[0]

    def file(self, id: str) -> Path:
        """Where the worker put the file with this ID, which the inputs or a param name.
        Refuses the run if it has no such file."""
        described = (self.get("files") or {}).get(id)
        if not described or "path" not in described:
            raise Refused(f"The run has no file {id}.")
        return Path(described["path"])

    @property
    def out_dir(self) -> Path:
        """The directory a result file is written to, to name in ``{"$file": name}``."""
        return Path(os.environ["IKI_OUT_DIR"])

    def qualify(self, type: str) -> str:
        """``type`` qualified: a name of this plugin's own, such as ``Protein``, is
        ``<plugin>.Protein``; a qualified one is itself."""
        return type if "." in type else f"{self.plugin}.{type}"

    def output(self) -> Output:
        """An empty output for this run, to fill and return."""
        return Output(self)


def read(path: Union[str, os.PathLike[str], None] = None, streamed: Iterable[str] = ()) -> Run:
    """The run input, from ``path`` or ``$IKI_INPUT``. One that names a version or kind
    this helper doesn't read is refused; a test's input may leave them out. The inputs
    ``streamed`` names are left out, an empty list in their place, for
    :meth:`Run.stream` to read a record at a time."""
    source = Path(path if path is not None else os.environ["IKI_INPUT"])
    names = frozenset(streamed)
    if names:
        given: Any = {}
        with source.open(encoding="utf-8") as text:
            for _ in _walk(text, names, given):
                pass
    else:
        given = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(given, dict):
        raise Refused(f"{source} isn't a run input.")
    if given.get("apiVersion", API_VERSION) != API_VERSION:
        raise Refused(
            f"The run input is {given['apiVersion']}, which this action helper "
            f"({VERSION}) doesn't read: vendor a newer one with `iki plugin vendor`."
        )
    if given.get("kind", "RunInput") != "RunInput":
        raise Refused(f"{source} is a {given['kind']}, not a RunInput.")
    return Run(given, source, names)


_SPACE = re.compile(r"[ \t\n\r]*")
_DECODER = json.JSONDecoder()


class _Reader:
    """A JSON text, read :data:`CHUNK` characters at a time: what's left of it is
    ``buffer[at:]``. Each value is decoded by the standard library's decoder."""

    def __init__(self, source: TextIO) -> None:
        self.source = source
        self.buffer = ""
        self.at = 0
        self.ended = False

    def _more(self) -> bool:
        piece = "" if self.ended else self.source.read(CHUNK)
        if not piece:
            self.ended = True
            return False
        self.buffer = self.buffer[self.at :] + piece
        self.at = 0
        return True

    def peek(self) -> str:
        """The next character that isn't white space, or "" at the end."""
        while True:
            space = _SPACE.match(self.buffer, self.at)
            self.at = space.end() if space else self.at
            if self.at < len(self.buffer):
                return self.buffer[self.at]
            if not self._more():
                return ""

    def take(self, character: str) -> None:
        if self.peek() != character:
            raise Refused(f"The run input isn't JSON: expected {character!r}.")
        self.at += 1

    def comma(self, closing: str) -> bool:
        """Past a separating comma, whether another member follows before ``closing``."""
        if self.peek() == ",":
            self.at += 1
            return True
        return self.peek() != closing

    def value(self) -> Any:
        """The next whole value, read on until the buffer holds all of it."""
        self.peek()
        while True:
            try:
                value, end = _DECODER.raw_decode(self.buffer, self.at)
            except json.JSONDecodeError:
                if self._more():
                    continue
                raise Refused("The run input isn't JSON.") from None
            # A number may go on past the buffer: read on, and decode it again.
            past = end == len(self.buffer) and not isinstance(value, (dict, list, str))
            if past and self._more():
                continue
            self.at = end
            return value


def _walk(
    source: TextIO,
    names: FrozenSet[str],
    run: Dict[str, Any],
) -> Iterator[Tuple[str, Any]]:
    """Each record of the inputs ``names`` names, in order, with its input's name;
    everything else fills ``run``, with an empty list for each of those inputs."""
    reader = _Reader(source)
    reader.take("{")
    while reader.peek() != "}":
        key = reader.value()
        reader.take(":")
        if key != "inputs":
            run[key] = reader.value()
        else:
            inputs: Dict[str, Any] = {}
            reader.take("{")
            while reader.peek() != "}":
                name = reader.value()
                reader.take(":")
                if name not in names:
                    inputs[name] = reader.value()
                else:
                    inputs[name] = []
                    reader.take("[")
                    while reader.peek() != "]":
                        yield name, reader.value()
                        if not reader.comma("]"):
                            break
                    reader.take("]")
                if not reader.comma("}"):
                    break
            reader.take("}")
            run["inputs"] = inputs
        if not reader.comma("}"):
            break
    reader.take("}")


def _id(entity: Union[Mapping[str, Any], str]) -> str:
    return entity if isinstance(entity, str) else str(entity["id"])


class Output:
    """What a run writes: the entities it updates and creates, its messages and its
    metrics. Iki writes all of it in one transaction, or none of it."""

    def __init__(self, run: Optional[Run] = None) -> None:
        self._run = run
        self.updates: Dict[str, List[Dict[str, Any]]] = {}
        self.creates: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, Any]] = []
        self.metrics: Dict[str, float] = {}
        #: Anything else run-output/v1 takes, by its key: `creates_file`, `park`.
        self.extra: Dict[str, Any] = {}

    def _qualify(self, type: str) -> str:
        if "." in type or self._run is None:
            return type
        return self._run.qualify(type)

    def update(
        self,
        input: str,
        entity: Union[Mapping[str, Any], str],
        values: Mapping[str, Any],
        **fields: Any,
    ) -> None:
        """New values of fields of an entity given as ``input``. ``fields`` are the
        update's others: ``reason``, ``require_unchanged``."""
        self.updates.setdefault(input, []).append(
            {"entity": _id(entity), "values": dict(values), **fields}
        )

    def create(
        self,
        type: str,
        values: Mapping[str, Any],
        key: Optional[str] = None,
        **fields: Any,
    ) -> Optional[Dict[str, str]]:
        """A new entity of ``type``, which is qualified with this plugin's name if it
        isn't already. ``fields`` are the create's others (``receipt``, ``fills``,
        ``derived_from``, ``origin``, ``made_with``). Given a ``key``, returns what a later
        create's ref field gives to name it, ``{"$create": key}``."""
        create: Dict[str, Any] = {"type": self._qualify(type), "values": dict(values), **fields}
        if key is not None:
            create["key"] = key
        self.creates.append(create)
        return None if key is None else {"$create": key}

    def message(
        self, text: str, level: str = "info", entity: Union[Mapping[str, Any], str, None] = None
    ) -> None:
        """A note for whoever reads the run: ``info``, ``warning`` or ``error``. An
        ``error`` about an entity fails its run. Past the 100 a run keeps, the last says
        how many more there were."""
        if level not in ("info", "warning", "error"):
            raise ValueError(f"A message's level is info, warning or error, not {level!r}.")
        message: Dict[str, Any] = {"level": level, "text": text[:MAX_TEXT]}
        if entity is not None:
            message["entity"] = _id(entity)
        self.messages.append(message)

    def info(self, text: str, entity: Union[Mapping[str, Any], str, None] = None) -> None:
        self.message(text, "info", entity)

    def warning(self, text: str, entity: Union[Mapping[str, Any], str, None] = None) -> None:
        self.message(text, "warning", entity)

    def error(self, text: str, entity: Union[Mapping[str, Any], str, None] = None) -> None:
        self.message(text, "error", entity)

    def metric(self, name: str, value: float) -> None:
        """A number about the run, kept on it, such as a score or a count."""
        self.metrics[name] = value

    def document(self) -> Dict[str, Any]:
        """The run output, as output.json holds it."""
        out: Dict[str, Any] = {"apiVersion": API_VERSION, "kind": "RunOutput"}
        if self.updates:
            out["updates"] = self.updates
        if self.creates:
            out["creates"] = self.creates
        out.update(self.extra)
        if self.messages:
            messages = self.messages
            if len(messages) > MAX_MESSAGES:
                # An error fails the run of the entity it's about, so none is dropped: past
                # the most a run keeps, the run fails with the first.
                errors = [m for m in messages if m["level"] == "error"]
                if len(errors) >= MAX_MESSAGES:
                    raise Refused(f"{len(errors)} problems, the first: {errors[0]['text']}")
                others = [m for m in messages if m["level"] != "error"]
                kept = errors + others[: MAX_MESSAGES - 1 - len(errors)]
                more = len(messages) - len(kept)
                messages = [*kept, {"level": "warning", "text": f"And {more} more."}]
            out["messages"] = messages
        if self.metrics:
            if len(self.metrics) > MAX_METRICS:
                raise Refused(f"A run keeps at most {MAX_METRICS} metrics.")
            out["metrics"] = self.metrics
        return out

    def write(self, path: Union[str, os.PathLike[str], None] = None) -> None:
        """Writes output.json to ``path`` or ``$IKI_OUTPUT``. Refuses the run if it's over
        what the worker reads."""
        write(self.document(), path)


def write(
    output: Union[Output, Mapping[str, Any]], path: Union[str, os.PathLike[str], None] = None
) -> None:
    """Writes ``output`` (an :class:`Output`, or run-output's fields as a dict) as
    output.json, to ``path`` or ``$IKI_OUTPUT``."""
    if isinstance(output, Output):
        document = output.document()
    else:
        document = {"apiVersion": API_VERSION, "kind": "RunOutput", **output}
    try:
        text = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except ValueError:
        raise Refused("A number the run computed isn't one: it's NaN or infinite.") from None
    if len(text.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise Refused(
            "What the run writes is over the 2.5 MB a run's output holds: give it fewer, "
            "or write its creates to a file in IKI_OUT_DIR."
        )
    Path(path if path is not None else os.environ["IKI_OUTPUT"]).write_text(text, encoding="utf-8")


class NotCanonical(ValueError):  # noqa: N818 - reads as "the JSON is not canonical"
    """A value canonical JSON can't hold: NaN, infinity, a key that isn't a string, or a
    string that isn't Unicode text."""


def canonical(value: Any) -> str:
    """``value`` as RFC 8785 canonical JSON (JCS), the JSON Iki signs: object keys sorted
    by their UTF-16 code units, no whitespace, strings as ECMAScript's ``JSON.stringify``
    writes them, and numbers as ECMAScript writes them (``99.0`` is ``99``, ``1e-05`` is
    ``0.00001``, ``1e21`` is ``1e+21``). Iki's server signs with this same function."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return _integer(value)
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, str):
        text = json.dumps(value, ensure_ascii=False)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise NotCanonical("Canonical JSON's strings are Unicode text.") from None
        return text
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(v) for v in value) + "]"
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise NotCanonical("Canonical JSON's keys are strings.")
        ordered = sorted(value, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(canonical(k) + ":" + canonical(value[k]) for k in ordered) + "}"
    raise NotCanonical(f"Canonical JSON can't hold a {type(value).__name__}.")


def digest(value: Any) -> str:
    """The SHA-256, in hex, of ``value``'s canonical JSON in UTF-8: the digest to state of
    a JSON value, which anyone can work out again from the value alone."""
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _integer(value: int) -> str:
    # ECMAScript numbers are doubles: integers beyond 2**53 are written as the double.
    return str(value) if abs(value) <= 2**53 else _number(float(value))


def _number(value: float) -> str:
    """As ECMAScript's Number::toString writes a double (RFC 8785 section 3.2.2.3)."""
    if not math.isfinite(value):
        raise NotCanonical("Canonical JSON can't hold NaN or infinity.")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    # Python's repr is the shortest string that reads back as the same double, as
    # ECMAScript's is: only the layout differs.
    shortest = Decimal(repr(abs(value))).as_tuple()
    written = "".join(map(str, shortest.digits))
    digits = written.rstrip("0") or "0"
    assert isinstance(shortest.exponent, int)  # noqa: S101 - finite
    exponent = shortest.exponent + len(written) - len(digits)
    k = len(digits)
    n = exponent + k  # the value is 0.digits * 10**n
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + digits
    e = n - 1
    mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
    return f"{sign}{mantissa}e{'+' if e >= 0 else '-'}{abs(e)}"


def progress(fraction: float, text: str = "") -> None:
    """Says how far the run has got, from 0 to 1, as the run's page shows it."""
    print(f"::progress {max(0.0, min(1.0, fraction)):.3g} {text}".rstrip(), flush=True)


def fail(reason: str) -> NoReturn:
    """Fails the attempt, with ``reason`` as the run's page shows it."""
    # One line, as the run's page shows it; spaces within it are the reason's own
    # (an SD file's terminator is "M  END").
    line = " ".join(str(reason).splitlines())[:MAX_TEXT]
    print(f"::error {line}", flush=True)
    sys.exit(1)


Action = Callable[[Run], Union[Output, Mapping[str, Any], None]]


def main(
    action: Union[Action, Mapping[str, Action]],
    argv: Optional[Iterable[str]] = None,
    refuse: Union[Type[Exception], Tuple[Type[Exception], ...]] = (),
    streamed: Iterable[str] = (),
) -> None:
    """Runs ``action`` on the run input and writes what it returns: an :class:`Output`,
    run-output's fields as a dict, or nothing for an empty output. Given commands by name,
    runs the one the command line's first argument names. A :class:`Refused` fails the
    attempt with its reason, and so does an exception of a class in ``refuse``, such as
    the ``ValueError`` a parser raises for a file it can't read. The inputs ``streamed``
    names are read a record at a time, with :meth:`Run.stream`."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if isinstance(action, Mapping):
            if not args or args[0] not in action:
                raise Refused(f"Name one of these commands: {', '.join(sorted(action))}.")
            chosen = action[args[0]]
        else:
            chosen = action
        run = read(streamed=streamed)
        try:
            result = chosen(run)
        except refuse as why:
            raise Refused(str(why)) from why
        write(result if result is not None else run.output())
    except OutsideServiceUnavailable as why:
        fail(f"{why} [iki-service:outside_service_unavailable:{why.service}]")
    except OutsideRecordNotFound as why:
        fail(f"{why} [iki-service:outside_record_not_found:{why.service}]")
    except Refused as why:
        fail(str(why))
