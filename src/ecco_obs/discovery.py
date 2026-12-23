"""Turn provider listings into Granule events and the catalog the planner reads.

Each collection is listed once per run however many Datasets read it. A complete listing is
compared with what is known: new and changed files are seen or revised, renamed files whose
content matches a lost Granule are moved, and the rest of the lost are withdrawn. An incomplete
listing changes nothing and keeps every Dataset that reads it out of the plan.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from ecco_obs import state
from ecco_obs.listing import Adapter, CompleteListing, IncompleteListing, ListingEntry
from ecco_obs.model import DataError, FailureClass, Granule, GranuleKey, ProviderError
from ecco_obs.state import Db, GranuleState, Listed


@dataclass(frozen=True, order=True)
class CollectionRef:
    """One provider collection."""

    provider: str
    collection: str

    def __str__(self) -> str:
        return f"{self.provider} {self.collection}"


class DiscoverySpec(Protocol):
    """What discovery needs from a Dataset's spec."""

    @property
    def name(self) -> str:
        """The Dataset."""

    @property
    def collections(self) -> Sequence[CollectionRef]:
        """The collections its Granules come from."""


@dataclass(frozen=True)
class Probed:
    """What a downloaded file says about itself: its checksum and coverage."""

    checksum: str
    coverage_start: datetime
    coverage_end: datetime


# Downloads and reads one listed file as the Granule it belongs to, which after a recorded move
# is not the entry's own id. Raises ProviderError or DataError when it cannot.
type Probe = Callable[[GranuleKey, ListingEntry], Probed]


@dataclass(frozen=True)
class Discovery:
    """The catalog to plan from, and the Datasets left out because a listing was incomplete."""

    catalog: dict[str, list[Granule]]
    incomplete: dict[str, list[str]] = field(default_factory=dict)


def discover(
    db: Db,
    run_id: str,
    specs: Sequence[DiscoverySpec],
    adapters: Mapping[str, Adapter],
    probe: Probe,
    *,
    max_withdrawal_share: float,
) -> Discovery:
    """List every collection the specs read, record what changed, and return the catalog.

    A complete listing that would withdraw more than `max_withdrawal_share` of a collection's
    Granules is held as incomplete, since a changed page layout or a mass rename looks the same.
    """
    refs = sorted({ref for spec in specs for ref in spec.collections})
    for ref in refs:
        if ref.provider not in adapters:
            raise KeyError(f"no adapter for provider {ref.provider}")
    known = state.granules(db)
    found: dict[CollectionRef, list[Granule]] = {}
    problems: dict[CollectionRef, IncompleteListing] = {}
    for ref in refs:
        listing = adapters[ref.provider].list(ref.collection)
        if isinstance(listing, CompleteListing):
            collection = _Collection(db, run_id, ref, known, probe, max_withdrawal_share)
            outcome = collection.reconcile(listing)
        else:
            outcome = listing
        if isinstance(outcome, IncompleteListing):
            problems[ref] = outcome
        else:
            found[ref] = outcome
    catalog: dict[str, list[Granule]] = {}
    incomplete: dict[str, list[str]] = {}
    for spec in specs:
        bad = [ref for ref in spec.collections if ref in problems]
        for ref in bad:
            detail = {
                "provider": ref.provider,
                "collection": ref.collection,
                "failure_class": problems[ref].failure.value,
            }
            state.dataset_incomplete(db, run_id, spec.name, problems[ref].reason, detail)
        if bad:
            incomplete[spec.name] = [f"{ref}: {problems[ref].reason}" for ref in bad]
        else:
            catalog[spec.name] = [g for ref in spec.collections for g in found[ref]]
    return Discovery(catalog, incomplete)


@dataclass(frozen=True)
class _Resolved:
    """A listing entry, the Granule identity it belongs to, and what was known of it."""

    entry: ListingEntry
    key: GranuleKey
    prior: GranuleState | None  # only if not withdrawn


@dataclass(frozen=True)
class _Failed:
    entry: ListingEntry
    error: ProviderError | DataError


@dataclass
class _Collection:
    db: Db
    run_id: str
    ref: CollectionRef
    known: Mapping[GranuleKey, GranuleState]
    probe: Probe
    max_withdrawal_share: float

    def reconcile(self, listing: CompleteListing) -> list[Granule] | IncompleteListing:
        active = {
            k: s
            for k, s in self.known.items()
            if (k.provider, k.collection) == (self.ref.provider, self.ref.collection)
            and not s.withdrawn
        }
        resolved = self._resolve(listing, active)
        if isinstance(resolved, IncompleteListing):
            return resolved
        # Counted before probing, so a rename that a probe would show to be a move still counts.
        losing = len(active.keys() - {r.key for r in resolved})
        if active and losing / len(active) > self.max_withdrawal_share:
            return IncompleteListing(
                f"would withdraw {losing} of {len(active)} Granules, "
                f"more than {self.max_withdrawal_share:.0%}"
            )
        current: dict[GranuleKey, tuple[Granule, Listed]] = {}
        new: list[tuple[Granule, Listed]] = []
        failed: list[tuple[_Resolved, _Failed]] = []
        for r in resolved:
            outcome = self._granule(r)
            if isinstance(outcome, _Failed):
                failed.append((r, outcome))
            elif r.prior is None:
                new.append(outcome)
            else:
                current[r.key] = outcome
        seen = {r.key for r in resolved}
        lost = {k: s for k, s in active.items() if k not in seen}
        moves = _moves(lost, new)
        targets = {g.key for g, _ in moves.values()}
        for g, listed in new:
            if g.key in targets:
                continue
            state.granule_listed(self.db, self.run_id, g, listed)
            current[g.key] = (g, listed)
        for old, (g, listed) in moves.items():
            moved = _with_id(g, old.id)
            state.granule_moved(self.db, self.run_id, moved, listed)
            current[old] = (moved, listed)
        for r, f in failed:
            self._probe_failed(r, f)
            if r.prior is not None:
                current[r.key] = (r.prior.granule, r.prior.listed)
        for key in sorted(lost.keys() - set(moves.keys())):
            state.granule_withdrawn(self.db, self.run_id, key, "missing from a complete listing")
        for key, (g, listed) in current.items():
            if active.get(key) is not None and key not in moves:
                state.granule_listed(self.db, self.run_id, g, listed)
        return sorted((g for g, _ in current.values()), key=lambda g: g.id)

    def _resolve(
        self, listing: CompleteListing, active: Mapping[GranuleKey, GranuleState]
    ) -> list[_Resolved] | IncompleteListing:
        by_name = {s.listed.name: k for k, s in active.items()}
        resolved = []
        for e in listing.entries:
            key = by_name.get(e.id)
            if key is None:
                own = GranuleKey(self.ref.provider, self.ref.collection, e.id)
                if own in active:
                    # The id belongs to a Granule since moved to another name.
                    taken = active[own].listed.name
                    return IncompleteListing(
                        f"{e.id} is a new file, but {e.id} is the id of the Granule "
                        f"listed as {taken}"
                    )
                resolved.append(_Resolved(e, own, None))
            else:
                resolved.append(_Resolved(e, key, active[key]))
        return resolved

    def _granule(self, r: _Resolved) -> tuple[Granule, Listed] | _Failed:
        e = r.entry
        listed = Listed(r.prior.listed.name if r.prior else e.id, e.modified, e.size)
        revision, start, end = e.checksum, e.coverage_start, e.coverage_end
        prior = r.prior.granule if r.prior else None
        unchanged = r.prior is not None and (r.prior.listed.modified, r.prior.listed.size) == (
            e.modified,
            e.size,
        )
        if revision is None and prior is not None and unchanged:
            revision = prior.revision
        if start is None and prior is not None and revision == prior.revision:
            start, end = prior.coverage_start, prior.coverage_end
        if revision is None or start is None or end is None:
            try:
                probed = self.probe(r.key, e)
            except (ProviderError, DataError) as exc:
                return _Failed(e, exc)
            revision = revision or probed.checksum
            if start is None or end is None:
                start, end = probed.coverage_start, probed.coverage_end
        g = Granule(
            provider=self.ref.provider,
            collection=self.ref.collection,
            id=r.key.id,
            revision=revision,
            revision_trust=e.revision_trust,
            coverage_start=start,
            coverage_end=end,
            url=e.url,
            checksum=revision,
        )
        return g, listed

    def _probe_failed(self, r: _Resolved, f: _Failed) -> None:
        failure = FailureClass.PROVIDER if isinstance(f.error, ProviderError) else FailureClass.DATA
        detail = {"url": f.entry.url, "failure_class": failure.value}
        state.granule_probe_failed(self.db, self.run_id, r.key, str(f.error), detail)


def _moves(
    lost: Mapping[GranuleKey, GranuleState], new: Sequence[tuple[Granule, Listed]]
) -> dict[GranuleKey, tuple[Granule, Listed]]:
    """Pair each lost Granule with the one new file of the same content, if exactly one each."""
    lost_by_revision = Counter(s.granule.revision for s in lost.values())
    new_by_revision = Counter(g.revision for g, _ in new)
    moves = {}
    for key, s in lost.items():
        rev = s.granule.revision
        if lost_by_revision[rev] == 1 and new_by_revision[rev] == 1:
            moves[key] = next((g, listed) for g, listed in new if g.revision == rev)
    return moves


def _with_id(g: Granule, id_: str) -> Granule:
    return Granule(
        provider=g.provider,
        collection=g.collection,
        id=id_,
        revision=g.revision,
        revision_trust=g.revision_trust,
        coverage_start=g.coverage_start,
        coverage_end=g.coverage_end,
        url=g.url,
        checksum=g.checksum,
    )
