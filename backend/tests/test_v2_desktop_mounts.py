"""The one place a desktop's mounts come from (V2-ORCA-07). Plain functions, no Docker."""

import pytest

from manager import desktop_mounts as dm
from manager.errors import InstallerError
from manager.plan.models import Plan


class _Plan:
    install_id = "abc123"


PLAN: Plan = _Plan()  # type: ignore[assignment]


@pytest.mark.req("V2-ORCA-07")
def test_the_shared_desktop_mounts_settings_library_and_outbox():
    mounts = dm.desktop_mounts(PLAN, None, None, frozenset())
    assert [(m.source, m.target, m.read_only, m.subpath) for m in mounts] == [
        ("orcaslicer:config", "/config", False, ""),
        ("hub:library", "/config/Files/Library", True, ""),
        ("orcaslicer:outbox", "/config/Files/Send to hub", False, ""),
        # Files the farm sends it (B49), which it opens and may tidy.
        ("orcaslicer:inbox", "/config/Files/From the farm", False, ""),
    ]


@pytest.mark.req("V2-ORCA-07")
def test_a_persons_desktop_has_its_own_settings_and_only_its_own_outbox_folder():
    mounts = {m.target: m for m in dm.desktop_mounts(PLAN, None, "alex", frozenset({"orcaslicer-users"}))}
    assert mounts["/config"].source == "person:alex"
    assert dm.volume_name(PLAN, mounts["/config"].source) == "ahi-abc123-orcaslicer-home-alex"
    outbox = mounts["/config/Files/Send to hub"]
    assert (outbox.source, outbox.subpath, outbox.read_only) == ("orcaslicer:outbox-people", "alex", False)
    assert mounts["/config/Files/Library"].read_only
    # Only their own folder of the people's inbox, too (B49).
    inbox = mounts["/config/Files/From the farm"]
    assert (inbox.source, inbox.subpath, inbox.read_only) == ("orcaslicer:inbox-people", "alex", False)


@pytest.mark.req("V2-ORCA-07")
@pytest.mark.parametrize("name", ["", "Alex", "../x", "a/b", "a b", "-a", "a" * 64])
def test_a_name_that_could_not_be_a_volume_or_could_collide_stops_it(name):
    with pytest.raises(InstallerError) as err:
        dm.desktop_mounts(PLAN, None, name or "", frozenset()) if name else dm.volume_name(PLAN, "person:")
    assert err.value.code in ("ORCASLICER_NAME_INVALID", "APPLY_INTERNAL_ERROR")


@pytest.mark.req("V2-ORCA-07")
def test_sources_name_volumes_of_this_installation():
    assert dm.volume_name(PLAN, "hub:library") == "ahi-abc123-hub-library"
    assert dm.volume_name(PLAN, "orcaslicer:outbox") == "ahi-abc123-orcaslicer-outbox"
    assert dm.volume_name(PLAN, "share:production") == "ahi-abc123-share-production"
    with pytest.raises(InstallerError):
        dm.volume_name(PLAN, "library")
