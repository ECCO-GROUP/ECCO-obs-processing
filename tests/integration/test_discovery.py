import shutil
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from ecco_obs import state
from ecco_obs.discovery import CollectionRef, Discovery, DiscoverySpec, Probed, discover
from ecco_obs.listing import CompleteListing, IncompleteListing, Listing, ListingEntry
from ecco_obs.model import DataError, FailureClass, GranuleKey, ProviderError, RecordKey, Step
from ecco_obs.planner import Plan, plan
from ecco_obs.state import Db, EventKind, Listed
from tests.fakes import Clock, FakeSpec

C1 = CollectionRef("podaac", "C1")
C2 = CollectionRef("podaac", "C2")
STAMP = datetime(2024, 3, 7, 4, 12, tzinfo=UTC)
DAY = date(2024, 3, 5)


def day_start(i: int) -> datetime:
    return datetime.combine(DAY + timedelta(days=i), datetime.min.time(), UTC)


def weak(name: str, *, folder: str = "2024", modified: datetime = STAMP) -> ListingEntry:
    """An entry as an HTML listing gives it: a URL and a modified time."""
    return ListingEntry(id=name, url=f"https://example.org/{folder}/{name}", modified=modified)


def strong(name: str, checksum: str, day: int = 0) -> ListingEntry:
    """An entry as CMR gives it: checksum and coverage too."""
    return ListingEntry(
        id=name,
        url=f"https://example.org/2024/{name}",
        modified=STAMP,
        checksum=checksum,
        coverage_start=day_start(day),
        coverage_end=day_start(day + 1),
    )


@dataclass
class FakeAdapter:
    listings: Mapping[str, Listing]
    calls: list[str] = field(default_factory=list)

    def list(self, collection: str) -> Listing:
        self.calls.append(collection)
        return self.listings[collection]


@dataclass
class FakeProbe:
    """Content is whatever the test says each file holds; coverage is the day it names."""

    content: dict[str, str]
    days: dict[str, int] = field(default_factory=dict)
    fail: dict[str, Exception] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def __call__(self, key: GranuleKey, entry: ListingEntry) -> Probed:
        self.calls.append(entry.url)
        if entry.url in self.fail:
            raise self.fail[entry.url]
        day = self.days.get(entry.id, 0)
        return Probed(f"md5:{self.content[entry.url]}", day_start(day), day_start(day + 1))


@dataclass(frozen=True)
class Spec:
    name: str
    collections: Sequence[CollectionRef] = (C1,)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "state.db"
    state.upgrade(path)
    return path


@pytest.fixture
def db(template: Path, tmp_path: Path) -> Iterator[Db]:
    path = tmp_path / "state.db"
    shutil.copy(template, path)
    db = state.connect(path, clock=Clock())
    yield db
    db.close()


def run_discovery(
    db: Db,
    listings: Mapping[str, Listing],
    probe: FakeProbe | None = None,
    specs: Sequence[DiscoverySpec] = (Spec("SSH"),),
    max_withdrawal_share: float = 1.0,
) -> Discovery:
    adapter = FakeAdapter(listings)
    return discover(
        db,
        state.start_run(db),
        specs,
        {"podaac": adapter},
        probe or FakeProbe({}),
        max_withdrawal_share=max_withdrawal_share,
    )


def complete(*entries: ListingEntry) -> CompleteListing:
    return CompleteListing(entries)


def kinds(db: Db, id_: str) -> list[EventKind]:
    return [e.kind for e in state.events_for(db, GranuleKey("podaac", "C1", id_))]


def build_all(db: Db, p: Plan) -> None:
    run_id = state.start_run(db)
    for item in p.items:
        state.record_built(db, run_id, item.key, item.expected)


def ids(found: Discovery, dataset: str = "SSH") -> list[str]:
    return sorted(g.id for g in found.catalog[dataset])


class TestListing:
    def test_a_weak_entry_is_probed_and_seen(self, db: Db) -> None:
        probe = FakeProbe({"https://example.org/2024/a.nc": "aa"})
        found = run_discovery(db, {"C1": complete(weak("a.nc"))}, probe)
        (g,) = found.catalog["SSH"]
        assert (g.id, g.revision, g.checksum) == ("a.nc", "md5:aa", "md5:aa")
        assert g.coverage_start == day_start(0)
        assert kinds(db, "a.nc") == [EventKind.SEEN]
        assert state.granules(db)[g.key].listed == Listed("a.nc", STAMP, None)

    def test_a_strong_entry_is_not_probed(self, db: Db) -> None:
        probe = FakeProbe({})
        found = run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))}, probe)
        assert ids(found) == ["a.nc"]
        assert probe.calls == []

    def test_an_unchanged_weak_entry_is_not_probed_again(self, db: Db) -> None:
        listing = {"C1": complete(weak("a.nc"))}
        run_discovery(db, listing, FakeProbe({"https://example.org/2024/a.nc": "aa"}))
        probe = FakeProbe({})
        found = run_discovery(db, listing, probe)
        assert probe.calls == []
        assert ids(found) == ["a.nc"]
        assert kinds(db, "a.nc") == [EventKind.SEEN]

    def test_a_published_checksum_without_coverage_is_probed_for_coverage(self, db: Db) -> None:
        entry = ListingEntry("a.nc", "https://example.org/2024/a.nc", checksum="md5:aa")
        probe = FakeProbe({"https://example.org/2024/a.nc": "ignored"}, days={"a.nc": 2})
        (g,) = run_discovery(db, {"C1": complete(entry)}, probe).catalog["SSH"]
        assert g.revision == "md5:aa"
        assert g.coverage_start == day_start(2)

    def test_coverage_without_a_checksum_is_probed_for_the_checksum_only(self, db: Db) -> None:
        url = "https://example.org/2024/a.nc"
        entry = ListingEntry(
            "a.nc", url, modified=STAMP, coverage_start=day_start(0), coverage_end=day_start(1)
        )
        probe = FakeProbe({url: "aa"}, days={"a.nc": 5})
        (g,) = run_discovery(db, {"C1": complete(entry)}, probe).catalog["SSH"]
        assert (g.revision, g.coverage_start) == ("md5:aa", day_start(0))

    def test_a_new_published_checksum_is_a_revision(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        (g,) = run_discovery(db, {"C1": complete(strong("a.nc", "md5:bb"))}).catalog["SSH"]
        assert g.revision == "md5:bb"
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.REVISED]

    def test_two_specs_on_one_collection_make_one_list_call(self, db: Db) -> None:
        adapter = FakeAdapter({"C1": complete(strong("a.nc", "md5:aa"))})
        specs = [Spec("SSH"), Spec("SSH_copy")]
        found = discover(
            db,
            state.start_run(db),
            specs,
            {"podaac": adapter},
            FakeProbe({}),
            max_withdrawal_share=1.0,
        )
        assert adapter.calls == ["C1"]
        assert ids(found, "SSH") == ids(found, "SSH_copy") == ["a.nc"]

    def test_a_spec_reading_two_collections_gets_both(self, db: Db) -> None:
        listings: dict[str, Listing] = {
            "C1": complete(strong("a.nc", "md5:aa")),
            "C2": complete(strong("b.nc", "md5:bb")),
        }
        found = run_discovery(db, listings, specs=[Spec("SSH", (C1, C2))])
        assert ids(found) == ["a.nc", "b.nc"]

    def test_the_catalog_plans_one_step_per_day(self, db: Db) -> None:
        listing = complete(strong("a.nc", "md5:aa", 0), strong("b.nc", "md5:bb", 1))
        spec = FakeSpec(grids={"ECCO_llc90": "h90"})
        found = run_discovery(db, {"C1": listing}, specs=[spec])
        p = plan([spec], found.catalog, state.records(db))
        assert [i.key.step for i in p.items] == [Step.day(DAY), Step.day(DAY + timedelta(1))]


class TestIncomplete:
    def test_an_incomplete_listing_withdraws_nothing(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        found = run_discovery(db, {"C1": IncompleteListing("page 3 timed out")})
        assert "SSH" not in found.catalog
        assert found.incomplete == {"SSH": ["podaac C1: page 3 timed out"]}
        assert not state.granules(db)[GranuleKey("podaac", "C1", "a.nc")].withdrawn

    def test_one_event_for_each_dataset_reading_the_collection(self, db: Db) -> None:
        specs = [Spec("SSH"), Spec("SST"), Spec("OTHER", (C2,))]
        listings: dict[str, Listing] = {
            "C1": IncompleteListing("page 3 timed out"),
            "C2": complete(),
        }
        found = run_discovery(db, listings, specs=specs)
        assert sorted(found.incomplete) == ["SSH", "SST"]
        assert found.catalog == {"OTHER": []}
        for dataset in ("SSH", "SST"):
            (event,) = state.events_for(db, dataset)
            assert event.kind is EventKind.INCOMPLETE
            assert event.reason == "page 3 timed out"
            assert event.detail == {
                "provider": "podaac",
                "collection": "C1",
                "failure_class": "provider",
            }
        assert state.events_for(db, "OTHER") == []

    def test_the_failure_class_is_recorded(self, db: Db) -> None:
        bad = IncompleteListing("a record has no URL", FailureClass.DATA)
        run_discovery(db, {"C1": bad})
        (event,) = state.events_for(db, "SSH")
        assert event.detail["failure_class"] == "data"

    def test_a_dataset_with_one_incomplete_collection_is_left_out(self, db: Db) -> None:
        listings: dict[str, Listing] = {
            "C1": complete(strong("a.nc", "md5:aa")),
            "C2": IncompleteListing("5xx"),
        }
        found = run_discovery(db, listings, specs=[Spec("SSH", (C1, C2))])
        assert found.catalog == {}
        assert found.incomplete == {"SSH": ["podaac C2: 5xx"]}

    def test_a_new_name_taken_by_a_moved_granule_is_incomplete(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        run_discovery(db, {"C1": complete(strong("b.nc", "md5:aa"))})
        found = run_discovery(
            db, {"C1": complete(strong("b.nc", "md5:aa"), strong("a.nc", "md5:cc"))}
        )
        assert found.incomplete == {
            "SSH": [
                "podaac C1: a.nc is a new file, but a.nc is the id of the Granule listed as b.nc"
            ]
        }


class TestWithdrawal:
    def test_a_complete_listing_missing_a_granule_withdraws_it(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"), strong("b.nc", "md5:bb", 1))})
        found = run_discovery(db, {"C1": complete(strong("b.nc", "md5:bb", 1))})
        assert ids(found) == ["b.nc"]
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]
        (event,) = state.events_for(db, GranuleKey("podaac", "C1", "a.nc"))[1:]
        assert event.reason == "missing from a complete listing"

    def test_records_built_from_a_withdrawn_granule_are_found(self, db: Db) -> None:
        spec = FakeSpec(grids={"ECCO_llc90": "h90", "TPOSE": "ht"})
        listing = complete(strong("a.nc", "md5:aa"), strong("b.nc", "md5:bb", 1))
        found = run_discovery(db, {"C1": listing}, specs=[spec])
        build_all(db, plan([spec], found.catalog, {}))
        assert state.built_from_withdrawn(db) == {}
        run_discovery(db, {"C1": complete(strong("b.nc", "md5:bb", 1))}, specs=[spec])
        lost = [GranuleKey("podaac", "C1", "a.nc")]
        assert state.built_from_withdrawn(db) == {
            RecordKey("SSH", Step.day(DAY), "ECCO_llc90"): lost,
            RecordKey("SSH", Step.day(DAY), "TPOSE"): lost,
        }

    def test_a_withdrawn_granule_listed_again_is_seen(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        run_discovery(db, {"C1": complete()})
        found = run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        assert ids(found) == ["a.nc"]
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.WITHDRAWN, EventKind.SEEN]

    def test_withdrawn_once_is_not_withdrawn_again(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        run_discovery(db, {"C1": complete()})
        run_discovery(db, {"C1": complete()})
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]


class TestWithdrawalGuard:
    TEN = tuple(strong(f"g{i}.nc", f"md5:{i:02x}", i) for i in range(10))

    def test_withdrawing_up_to_the_share_goes_ahead(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(*self.TEN)})
        found = run_discovery(db, {"C1": complete(*self.TEN[2:])}, max_withdrawal_share=0.2)
        assert len(found.catalog["SSH"]) == 8
        assert kinds(db, "g0.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]

    def test_withdrawing_more_than_the_share_is_held(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(*self.TEN)})
        found = run_discovery(db, {"C1": complete(*self.TEN[3:])}, max_withdrawal_share=0.2)
        assert found.catalog == {}
        assert found.incomplete == {
            "SSH": ["podaac C1: would withdraw 3 of 10 Granules, more than 20%"]
        }
        (event,) = state.events_for(db, "SSH")
        assert event.kind is EventKind.INCOMPLETE
        assert not any(s.withdrawn for s in state.granules(db).values())

    def test_a_held_listing_probes_and_records_nothing(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(*self.TEN)})
        before = state.granules(db)
        renamed = [weak(f"new{i}.nc") for i in range(10)]
        probe = FakeProbe({})
        found = run_discovery(db, {"C1": complete(*renamed)}, probe, max_withdrawal_share=0.5)
        assert "would withdraw 10 of 10" in found.incomplete["SSH"][0]
        assert probe.calls == []
        assert state.granules(db) == before

    def test_a_zero_share_holds_any_withdrawal(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(*self.TEN)})
        found = run_discovery(db, {"C1": complete(*self.TEN[1:])}, max_withdrawal_share=0.0)
        assert "would withdraw 1 of 10" in found.incomplete["SSH"][0]
        assert run_discovery(db, {"C1": complete(*self.TEN[1:], self.TEN[0])}).incomplete == {}

    def test_an_empty_collection_has_nothing_to_guard(self, db: Db) -> None:
        found = run_discovery(db, {"C1": complete(*self.TEN)}, max_withdrawal_share=0.0)
        assert len(found.catalog["SSH"]) == 10

    def test_withdrawn_granules_do_not_count(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(*self.TEN)})
        run_discovery(db, {"C1": complete(*self.TEN[1:])})
        # 1 of the 9 still listed is lost; the one already withdrawn is not counted again.
        found = run_discovery(db, {"C1": complete(*self.TEN[2:])}, max_withdrawal_share=1 / 9)
        assert found.incomplete == {}


class TestMoves:
    def test_a_restamped_file_with_unchanged_content_is_not_revised(self, db: Db) -> None:
        url = "https://example.org/2024/a.nc"
        run_discovery(db, {"C1": complete(weak("a.nc"))}, FakeProbe({url: "aa"}))
        later = STAMP + timedelta(days=3)
        probe = FakeProbe({url: "aa"})
        (g,) = run_discovery(db, {"C1": complete(weak("a.nc", modified=later))}, probe).catalog[
            "SSH"
        ]
        assert probe.calls == [url]
        assert g.revision == "md5:aa"
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.SEEN]
        assert state.granules(db)[g.key].listed.modified == later

    def test_a_file_moved_to_another_directory_keeps_its_identity(self, db: Db) -> None:
        run_discovery(
            db, {"C1": complete(weak("a.nc"))}, FakeProbe({"https://example.org/2024/a.nc": "aa"})
        )
        probe = FakeProbe({})
        found = run_discovery(db, {"C1": complete(weak("a.nc", folder="v2/2024"))}, probe)
        (g,) = found.catalog["SSH"]
        assert probe.calls == []
        assert (g.id, g.url, g.revision) == ("a.nc", "https://example.org/v2/2024/a.nc", "md5:aa")
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.SEEN]

    def test_a_renamed_file_with_matching_checksum_is_moved(self, db: Db) -> None:
        run_discovery(
            db, {"C1": complete(weak("a.nc"))}, FakeProbe({"https://example.org/2024/a.nc": "aa"})
        )
        probe = FakeProbe({"https://example.org/2024/a_v2.nc": "aa"})
        (g,) = run_discovery(db, {"C1": complete(weak("a_v2.nc"))}, probe).catalog["SSH"]
        assert (g.id, g.url, g.revision) == ("a.nc", "https://example.org/2024/a_v2.nc", "md5:aa")
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.MOVED]
        assert kinds(db, "a_v2.nc") == []
        assert state.granules(db)[g.key].listed.name == "a_v2.nc"

    def test_a_moved_granule_is_found_by_its_new_name_next_run(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        run_discovery(db, {"C1": complete(strong("b.nc", "md5:aa"))})
        found = run_discovery(db, {"C1": complete(strong("b.nc", "md5:bb"))})
        (g,) = found.catalog["SSH"]
        assert (g.id, g.revision) == ("a.nc", "md5:bb")
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.MOVED, EventKind.REVISED]

    def test_a_renamed_file_with_new_content_is_a_withdrawal_and_a_new_granule(
        self, db: Db
    ) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        found = run_discovery(db, {"C1": complete(strong("a_v2.nc", "md5:bb"))})
        assert ids(found) == ["a_v2.nc"]
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]
        assert kinds(db, "a_v2.nc") == [EventKind.SEEN]

    def test_a_checksum_matching_two_lost_granules_is_not_a_move(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"), strong("b.nc", "md5:aa"))})
        found = run_discovery(db, {"C1": complete(strong("c.nc", "md5:aa"))})
        assert ids(found) == ["c.nc"]
        assert kinds(db, "a.nc") == kinds(db, "b.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]

    def test_two_new_files_matching_one_lost_granule_are_not_a_move(self, db: Db) -> None:
        run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))})
        found = run_discovery(
            db, {"C1": complete(strong("b.nc", "md5:aa"), strong("c.nc", "md5:aa"))}
        )
        assert ids(found) == ["b.nc", "c.nc"]
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.WITHDRAWN]

    def test_a_move_plans_nothing(self, db: Db) -> None:
        spec = FakeSpec(grids={"ECCO_llc90": "h90"})
        found = run_discovery(db, {"C1": complete(strong("a.nc", "md5:aa"))}, specs=[spec])
        build_all(db, plan([spec], found.catalog, {}))
        found = run_discovery(db, {"C1": complete(strong("b.nc", "md5:aa"))}, specs=[spec])
        assert plan([spec], found.catalog, state.records(db)).items == ()


class TestProbeFailure:
    @pytest.mark.parametrize("error", [ProviderError("timed out"), DataError("no time variable")])
    def test_a_failed_probe_of_a_new_file_is_not_planned(self, db: Db, error: Exception) -> None:
        url = "https://example.org/2024/a.nc"
        found = run_discovery(db, {"C1": complete(weak("a.nc"))}, FakeProbe({}, fail={url: error}))
        assert found.catalog == {"SSH": []}
        (event,) = state.events_for(db, GranuleKey("podaac", "C1", "a.nc"))
        assert event.kind is EventKind.FAILED
        assert event.reason == str(error)
        assert event.detail["url"] == url
        assert GranuleKey("podaac", "C1", "a.nc") not in state.granules(db)

    def test_a_failed_reprobe_keeps_the_known_revision(self, db: Db) -> None:
        url = "https://example.org/2024/a.nc"
        run_discovery(db, {"C1": complete(weak("a.nc"))}, FakeProbe({url: "aa"}))
        later = weak("a.nc", modified=STAMP + timedelta(days=1))
        probe = FakeProbe({}, fail={url: ProviderError("timed out")})
        (g,) = run_discovery(db, {"C1": complete(later)}, probe).catalog["SSH"]
        assert g.revision == "md5:aa"
        assert kinds(db, "a.nc") == [EventKind.SEEN, EventKind.FAILED]
        # The stored stamp is unchanged, so the next run probes again.
        assert state.granules(db)[g.key].listed.modified == STAMP

    def test_a_failed_probe_is_not_a_withdrawal(self, db: Db) -> None:
        url = "https://example.org/2024/a.nc"
        run_discovery(db, {"C1": complete(weak("a.nc"))}, FakeProbe({url: "aa"}))
        later = weak("a.nc", modified=STAMP + timedelta(days=1))
        run_discovery(db, {"C1": complete(later)}, FakeProbe({}, fail={url: DataError("x")}))
        assert not state.granules(db)[GranuleKey("podaac", "C1", "a.nc")].withdrawn

    def test_an_unexpected_error_is_not_swallowed(self, db: Db) -> None:
        url = "https://example.org/2024/a.nc"
        with pytest.raises(KeyError):
            run_discovery(db, {"C1": complete(weak("a.nc"))}, FakeProbe({}, fail={url: KeyError()}))


def test_unknown_provider_is_refused(db: Db) -> None:
    with pytest.raises(KeyError, match="nobody"):
        run_discovery(db, {}, specs=[Spec("SSH", (CollectionRef("nobody", "C1"),))])
