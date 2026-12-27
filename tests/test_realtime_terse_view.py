"""The terse view of the real-time window (« Détaillée » unchecked) shows
what the two-way poll did, not only the one-way passes.

Found in production: the downloads of a two-way mapping (« ⇄ Changes on
Proton for the two-way mappings » and its « [download] » lines) appeared only
in the detailed view. The markers of the watchers stay hidden there."""

import types

import pytest


@pytest.fixture
def visible():
    ed = pytest.importorskip("proton_mapping_editor")
    cls = next(c for c in vars(ed).values()
               if isinstance(c, type) and "_event_visible" in vars(c))
    fake = types.SimpleNamespace(
        detailed_var=types.SimpleNamespace(get=lambda: False))
    return lambda line: cls._event_visible(fake, line)


@pytest.mark.parametrize("line", [
    "[08:11:12] ⇄ Changements sur Proton pour les mappings bidirectionnels :",
    "[08:11:12]     [download] téléchargé /nas/Both ways/x.apk",
    "[08:11:12]     [restore] /nas/Both ways/y.txt",
    "[08:11:12]     [trash] /nas/Both ways/z.txt",
    "[08:11:12] ⇄ Two-way sync from Proton resumed.",
    "[08:11:12] ℹ [full-listing] Both ways: reading the whole Proton side",
    "[08:11:12] [destination-missing] /my-files/Backups/Up",
])
def test_the_two_way_poll_shows_in_the_terse_view(visible, line):
    assert visible(line)


@pytest.mark.parametrize("line", [
    # A folder may carry ⇄ in its name: citing it does not make the line one
    # of the poll's.
    "[07:37:23]     • /nas/Docs/Mine ⇄ Proton",
    "[07:37:54]   + cible ajoutée : [nfs] /nas/Docs/Mine ⇄ Proton",
    "[08:11:12] ADD /nas/Both ways/x.apk -> marqueur sur /nas/Both ways",
    "[08:11:12] DEL /nas/Both ways/x.apk -> marker on /nas/Both ways",
])
def test_lines_that_only_name_a_folder_stay_hidden(visible, line):
    assert not visible(line)
