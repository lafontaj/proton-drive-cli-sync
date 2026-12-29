"""Two-way reconcile for one entry of the ``sync_mappings`` key (direction "twoway").

Entries of ``mappings`` stay one-way and never reach this module. Downloads go through the engine's ``run_cli``. A failed
download does not replace the local file and does not rewrite its sync row.
A failed remote listing does not update the sync database for that folder.
"""

__version__ = "1.13.2"

import os
import posixpath
import re
import shutil
import sys
import tempfile

import syncdb


def _load_engine():
    """The running engine.

    ``python proton_sync.py`` executes that file as ``__main__``. Importing
    ``proton_sync`` again would be a second module, with its own counters, so
    a failure recorded here would not change the pass exit code.
    """
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "run_cli") and hasattr(main, "get_remote_listing"):
        return main
    import proton_sync
    return proton_sync


_ps = _load_engine()

try:
    from i18n import _
except ImportError:
    def _(s):
        return s


_DOC_TYPES = ("document", "spreadsheet", "proton-doc")
_CONFLICT_MARK = " (proton conflict)"
_CONFLICT_STEM = re.compile(r" \(proton conflict(?: \d+)?\)$")
WEB_DOCUMENT_LINE = (
    "Proton web document. Open it on the web. This copy is not uploaded."
)


class _Paused:
    """What a trigger returns for a mapping it did not run this pass."""

    def __bool__(self):
        return False

    def __repr__(self):
        return "PAUSED"


PAUSED = _Paused()


def sync_mapping(mapping, config_path, cache, exclusions, dry_run=False,
                 verbose=False, allow_mass_delete=False, global_ex=None,
                 delete=False, changes=None, events_read=None,
                 report=None, extra_folders=None, local_dirs=None):
    """Reconcile one twoway mapping. Returns True when the tree completed.

    ``delete`` is the pass's ``--delete`` switch. Without it nothing is
    removed on either side, whatever the mapping says.

    ``changes`` (a folder mapping only) is what the events probe reported for
    the Proton folder: the pass then looks only at the folders those changes
    and the local tree point at (``_sync_changes``). None lists everything.

    ``report`` is a dict of the caller's: ``deletions_waiting`` is set in it
    when a deletion was left for a later pass (deletions off, or a guard
    refused), and ``waiting_folders`` holds the Proton folders concerned
    (relative to the mapping root, "" for the root). ``extra_folders`` is such
    a list kept from an earlier pass: a scoped pass looks at them too.

    ``local_dirs`` (a scoped pass only): the local folders the real-time
    watchers named. The local side is then limited to them, plus the rows not
    settled, instead of a walk of the whole tree; an empty list looks at no
    local folder (the real-time poll, which only follows Proton).
    """
    source = mapping.get("source") or ""
    # The mount is checked before anything is read or written, whichever way
    # the pass goes: a full listing downloads as much as a scoped pass does.
    guard_root = (os.path.dirname(source) if mapping.get("type") == "file"
                  else source)
    if not _source_checked(mapping, guard_root, scoped=changes is not None,
                           verbose=verbose):
        return False
    if mapping.get("type") == "file":
        ctx = _context(mapping, config_path, cache, exclusions, dry_run,
                       verbose, allow_mass_delete, source_root=os.path.dirname(source),
                       global_ex=global_ex, delete=delete)
        with ctx.db:
            try:
                return _sync_file(source, mapping.get("dest_parent") or "", ctx)
            finally:
                _relist_sent(ctx)
    ctx = _context(mapping, config_path, cache, exclusions, dry_run,
                   verbose, allow_mass_delete, source_root=source,
                   global_ex=global_ex, delete=delete)
    ctx.report = report if report is not None else {}
    with ctx.db:
        try:
            if changes is not None:
                return _sync_changes(ctx, source, mapping.get("dest_parent") or "",
                                     changes, events_read, extra_folders,
                                     local_dirs)
            _apply_moves(ctx, _remote_folder(source, mapping.get("dest_parent") or "", ctx))
            return _sync_dir(source, mapping.get("dest_parent") or "", ctx)
        finally:
            _relist_sent(ctx)


_CONFLICT_TEXT = {
    "local-same": "same local folder as {o}",
    "local-parent": "its local folder contains the one of {o}",
    "local-child": "its local folder is inside the one of {o}",
    "arrival-same": "same Proton folder as {o}: {d}",
    "arrival-inside": "its Proton folder is inside the one of {o}: {d}",
    "arrival-contains": "its Proton folder contains the one of {o}: {d}",
}


def plan(sync_mappings, upload_mappings):
    """Split the ``sync_mappings`` entries into (runnable, skipped).

    skipped is a list of (mapping, log line). Nothing here runs an entry: an
    unknown direction or type, or an overlap with another mapping, only
    produces a line. Checked on every load of the file."""
    import mapping_keys
    skipped, ok = [], []
    for m in sync_mappings:
        if not isinstance(m, dict):
            skipped.append((m, _("Two-way entry skipped: not a mapping object")))
        elif m.get("direction") not in mapping_keys.SYNC_DIRECTIONS:
            skipped.append((m, _("Sync mapping skipped: unknown direction {d!r}: {s}")
                            .format(d=m.get("direction"), s=m.get("source", ""))))
        elif m.get("type") not in mapping_keys.SYNC_TYPES:
            skipped.append((m, _("Sync mapping skipped: unknown type {t!r}: {s}")
                            .format(t=m.get("type"), s=m.get("source", ""))))
        elif not m.get("source") or not m.get("dest_parent"):
            skipped.append((m, _("Sync mapping skipped: source or destination missing: {s}")
                            .format(s=m.get("source", ""))))
        else:
            ok.append(m)
    conflicts = mapping_keys.sync_mapping_conflicts(ok, upload_mappings)
    runnable = []
    for i, m in enumerate(ok):
        hit = conflicts.get(i)
        if hit:
            reason, other, detail = hit
            why = _(_CONFLICT_TEXT[reason]).format(o=other.get("source", "?"), d=detail)
            skipped.append((m, _("Two-way mapping not run: {s} ({w})")
                            .format(s=m["source"], w=why)))
        else:
            runnable.append(m)
    return runnable, skipped


def scope(sync_mappings, upload_mappings, blocked=None):
    """The two-way entries a pass runs, before any ``--only-source``:
    (runnable, skipped), skipped being a list of (mapping, log line).

    ``plan`` plus the overlaps with the other service's file (``blocked``
    maps id(mapping) to (reason, other, detail, file)). Prints nothing: the
    engine counts the runnable ones in its header before the pass starts,
    and ``run_pass`` prints the skipped ones when it gets to them."""
    runnable, skipped = plan(sync_mappings, upload_mappings)
    if blocked:
        still = []
        for m in runnable:
            hit = blocked.get(id(m))
            if hit:
                reason, other, detail, where = hit
                why = _(_CONFLICT_TEXT[reason]).format(o=other.get("source", "?"), d=detail)
                skipped.append((m, _("Two-way mapping not run: {s} ({w}, in the "
                                     "mappings file {f})").format(
                                         s=m["source"], w=why, f=where)))
            else:
                still.append(m)
        runnable = still
    return runnable, skipped


def restrict(runnable, only_source):
    """Keep the entries whose source is one of ``only_source`` (all of them
    when it is empty)."""
    if not only_source:
        return list(runnable)
    wanted = {os.path.normpath(s) for s in only_source}
    return [m for m in runnable if os.path.normpath(m["source"]) in wanted]


def run_pass(sync_mappings, upload_mappings, config_path, cache, global_ex,
             only_source=None, dry_run=False, verbose=False, allow_mass_delete=False, delete=False,
             full_check=False, blocked=None, first=1, total=None,
             local_dirs=None, reset=False):
    """Run the two-way pass of one engine run. Returns a list of
    (source, complete, unreadable) for the health report.

    Every mapping goes through the events trigger (``twoway_events``); one
    it paused (``PAUSED``) is not counted and not in the health list.
    ``upload_mappings`` is the full ``mappings`` list, for the overlap check;
    ``blocked`` as in ``scope``. The mappings are numbered as the upload
    ones, after them: ``first`` is the number of the first two-way mapping,
    ``total`` the number of mappings of the whole pass (both kinds); by
    default they are numbered on their own. ``local_dirs``: see
    ``sync_mapping`` (None, the scheduled pass, walks the whole local tree).
    ``reset``: forget what the database remembers of each mapping run
    (``forget_mapping``) before it runs, so it is reconciled as a first pass."""
    import twoway_events
    runnable, skipped = scope(sync_mappings, upload_mappings, blocked)
    for _skipped, line in skipped:
        print("  \u23ed " + line)
    runnable = restrict(runnable, only_source)
    if reset and not dry_run:
        for m in runnable:
            forget_mapping(config_path, m.get("source") or "")
            print("  ♻ [reset] " + _(
                "{s}: what this two-way mapping remembered is forgotten; this "
                "pass brings both sides together again without deleting "
                "anything.").format(s=m.get("source") or ""))
    # Before anything reads the memory (twoway_events decides on it whether to
    # list everything): a memory built for another destination is not used.
    runnable = [m for m in runnable
                if check_identity(config_path, m, dry_run=dry_run)]
    if total is None:
        total = first - 1 + len(runnable)
    # The event stream, read once in this run for every mapping (see
    # twoway_events.begin_pass): each mapping then takes its own changes.
    twoway_events.begin_pass(runnable, config_path, dry_run=dry_run)
    try:
        out = _run_each(runnable, first, total, config_path, cache, global_ex,
                        dry_run, verbose, allow_mass_delete, delete, full_check,
                        local_dirs)
    except BaseException:
        twoway_events.abandon_pass()
        raise
    twoway_events.end_pass()
    return out


def _run_each(runnable, first, total, config_path, cache, global_ex, dry_run,
              verbose, allow_mass_delete, delete, full_check, local_dirs=None):
    import twoway_events
    out = []
    for i, m in enumerate(runnable, first):
        print(_("\n▶ Two-way mapping {i}/{n}: {s}  =>  {d}").format(
            i=i, n=total, s=m["source"], d=m["dest_parent"]))
        _ps._RUN.mappings_total += 1
        if not os.path.exists(m["source"]):
            print(_("  ❌ Source not found, skipped: {s}").format(s=m["source"]))
            _ps._RUN.add("sources_missing")
            continue
        complete = twoway_events.run_mapping(
            m, config_path, cache, _ps.mapping_exclusions(m, global_ex),
            dry_run=dry_run, verbose=verbose, allow_mass_delete=allow_mass_delete,
            global_ex=global_ex, delete=delete, full_check=full_check,
            local_dirs=local_dirs)
        # Liens laissés de côté : le même bilan, la même ligne qu'un mapping à
        # sens unique (proton_sync._report_links) ; rien s'il n'y en a pas.
        _ps._report_links()
        if complete is PAUSED:
            _ps._RUN.mappings_total -= 1
            continue
        if complete:
            _ps._RUN.add("mappings_complete")
        out.append((m["source"], bool(complete), _ps._take_unreadable()))
        cache.save()
    return out


def sync_tree(mapping, local_dir, remote_parent, config_path, cache, exclusions,
              dry_run=False, verbose=False, allow_mass_delete=False, global_ex=None,
              delete=False):
    """Reconcile one folder of a twoway mapping (a full pass or a subpath)."""
    ctx = _context(mapping, config_path, cache, exclusions, dry_run,
                   verbose, allow_mass_delete,
                   source_root=mapping.get("source") or local_dir,
                   global_ex=global_ex, delete=delete)
    with ctx.db:
        try:
            return _sync_dir(local_dir, remote_parent, ctx)
        finally:
            _relist_sent(ctx)


# ── Scoped pass (events trigger) ─────────────────────────────────────────────
# Events only decide which folders to look at; the listing stays the truth. A
# folder is listed when an event or the local tree points at it, or when it
# holds something that is not settled. Every reconcile rule and guard is the
# one of the full pass.


def _note_waiting(ctx, remote_folder):
    """Remember, in the report, the Proton folder a held deletion belongs to."""
    root = _remote_folder(
        ctx.source_root, ctx.mapping.get("dest_parent") or "", ctx)
    root = root.rstrip("/")
    folder = remote_folder.rstrip("/")
    if folder == root:
        rel = ""
    elif folder.startswith(root + "/"):
        rel = folder[len(root) + 1:]
    else:
        return
    ctx.report.setdefault("waiting_folders", set()).add(rel)


def _source_checked(mapping, guard_root, scoped, verbose=False):
    """True when the mapping's source may be read and written.

    A two-way mapping downloads into its source, deletions or not: if an NFS
    share is not mounted, a download would land on the local disk under the
    empty mount point. So the source type must be declared and, for NFS, the
    mount must be alive. When it is not, nothing is read or changed, the
    mapping counts as a missing source (the pass ends with failures) and one
    line says why. ``scoped``: a pass started by the changes kept from the
    event stream, which wait for the next pass."""
    source = mapping.get("source") or ""
    if mapping.get("source_kind") not in ("nfs", "local"):
        text = _("The source type (NFS or local) of {s} is not declared, so "
                 "its mount cannot be checked and nothing was synced. Open the "
                 "mapping in the editor, confirm the source type and save it."
                 ).format(s=source)
    else:
        ok, reason = _ps._delete_guard_ok(guard_root, mapping.get("source_kind"),
                                          verbose=verbose)
        if ok:
            return True
        text = _("The mount check failed for {s}, so nothing was read or "
                 "changed: {r}").format(s=source, r=reason)
    if scoped:
        text += " " + _("The changes on Proton wait for the next pass.")
    print("  ⚠  " + text)
    _ps._RUN.add("sources_missing")
    return False


def _sync_changes(ctx, source, dest_parent, changes, events_read,
                  extra_folders=None, local_dirs=None):
    """A pass limited to the folders ``changes`` and the local tree point at.

    The mount was checked by ``sync_mapping`` before this pass: when it fails
    the pass does not run and the caller does not acknowledge the events."""
    remote_root = _remote_folder(source, dest_parent, ctx)
    ctx.scoped = True
    _apply_moves(ctx, remote_root,
                 lambda c, root, files, folders: _event_moves(
                     c, root, files, folders, changes))
    held = {os.path.join(ctx.source_root, *rel.split("/")) if rel
            else ctx.source_root
            for rel in (extra_folders or ()) if _safe_rel(rel)}
    local = (_local_dirty(ctx) if local_dirs is None
             else _local_named(ctx, local_dirs))
    dirty = _event_folders(ctx, changes) | local | ctx.moved_parents | held
    wanted = set()
    for folder in dirty:
        while folder not in wanted and _inside_or_root(ctx, folder):
            wanted.add(folder)
            folder = os.path.dirname(folder)
    ctx.wanted = wanted
    complete = _sync_dir(source, dest_parent, ctx)
    print("  ℹ  [events] " + _(
        "{c} change(s) on Proton, {n} folder(s) looked at.").format(
            c=len(changes), n=ctx.looked))
    return complete


def _safe_rel(rel):
    """A kept folder is "" (the root) or a plain relative path."""
    if not isinstance(rel, str):
        return False
    return rel == "" or not (rel.startswith("/") or any(
        p in ("", ".", "..") for p in rel.split("/")))


def _inside_or_root(ctx, path):
    root = ctx.source_root.rstrip(os.sep)
    return path == root or path.startswith(root + os.sep)


def _event_folders(ctx, changes):
    """Local folders holding a path an event names, or its old path. A name
    that is excluded anywhere in the path never counts."""
    found = set()
    for change in changes:
        for rel in (change.get("path"), change.get("from")):
            if not rel:
                continue
            parts = rel.split("/")
            if any(_ps._name_excluded(ctx.exclusions, p) for p in parts):
                continue
            found.add(os.path.join(ctx.source_root, *parts[:-1]))
    return found


def _row_stale(path, row):
    """True when the file is not the one the row recorded: size, mtime or inode
    differ, or it is gone. Stat only, no hashing."""
    try:
        st = os.stat(path)
    except OSError:
        return True
    return (st.st_size != row.get("claimed_size")
            or float(st.st_mtime) != row.get("local_mtime")
            or st.st_ino != row.get("local_inode"))


def _local_dirty(ctx):
    """Local folders with a new, changed or vanished item, or holding a row
    that is not settled. Read from the disk and the database; no CLI call."""
    files, folders = _mapping_rows(ctx)
    dirty = set()
    for row in files:
        path = row["local_path"]
        if not _local_inside_mapping(ctx, path):
            continue
        if row.get("state") != "synced" or _row_stale(path, row):
            dirty.add(os.path.dirname(path))
    for row in folders:
        path = row["local_path"]
        if not _local_inside_mapping(ctx, path):
            continue
        if (not os.path.lexists(path)
                or not (row.get("local_seen") and row.get("remote_seen"))):
            dirty.add(os.path.dirname(path))
    known_files = {r["local_path"] for r in files}
    known_folders = {r["local_path"] for r in folders}
    for parent, dirs, names in os.walk(ctx.source_root):
        kept = []
        for name in dirs:
            path = os.path.join(parent, name)
            if _name_ignored(ctx, name):
                continue
            if os.path.islink(path):
                _note_link(ctx, path)
                continue
            kept.append(name)
            if path not in known_folders:
                dirty.add(parent)
        dirs[:] = kept
        for name in names:
            path = os.path.join(parent, name)
            if not _name_ignored(ctx, name) and os.path.islink(path):
                _note_link(ctx, path)
                continue
            if (not _name_ignored(ctx, name) and os.path.isfile(path)
                    and not os.path.islink(path)
                    and path not in known_files):
                dirty.add(parent)
    return dirty


def _local_named(ctx, local_dirs):
    """The local side of a real-time pass: the folders the watchers named,
    and those holding a row that is not settled (a failed transfer is tried
    again). Read from the database only: no walk of the tree, no stat. A
    folder the watchers missed is seen by the next scheduled pass."""
    files, folders = _mapping_rows(ctx)
    dirty = set()
    for row in files:
        if (_local_inside_mapping(ctx, row["local_path"])
                and row.get("state") != "synced"):
            dirty.add(os.path.dirname(row["local_path"]))
    for row in folders:
        if (_local_inside_mapping(ctx, row["local_path"])
                and not (row.get("local_seen") and row.get("remote_seen"))):
            dirty.add(os.path.dirname(row["local_path"]))
    for folder in local_dirs:
        folder = os.path.normpath(folder)
        if not _inside_or_root(ctx, folder):
            continue
        # A folder inside an excluded one (the file manager's .Trash-1000,
        # where a file "deleted" here goes) is not looked at, nor are its
        # parents on its behalf: a pass for it would otherwise see, in the
        # parent, the files that just left, as for an upload mapping.
        rel = os.path.relpath(folder, ctx.source_root)
        segment = next((part for part in rel.split(os.sep)
                        if part not in ("", ".") and _name_ignored(ctx, part)),
                       None)
        if segment is not None:
            print("  🚫 [subpath-excluded] " + _(
                "subpath excluded (“{s}” filtered), skipped: {p}").format(
                    s=segment, p=folder))
            continue
        dirty.add(folder)
    return dirty


def _event_moves(ctx, remote_root, files, folders, changes):
    """The Proton side of _apply_moves from the ``moved`` changes: {node id:
    (new Proton path, type, entry)}. The row is found by its old Proton path.
    A file needs a SHA-1 equal to the row's, else the normal pass decides."""
    base = remote_root.rstrip("/") + "/"
    by_file = {r["remote_path"]: r for r in files}
    by_folder = {r["remote_path"]: r for r in folders}
    found = {}
    for change in changes:
        old = change.get("from")
        if change.get("action") != "moved" or not old:
            continue
        new_remote = base + change["path"]
        if change.get("type") == "folder":
            row = by_folder.get(base + old)
            if row and row.get("remote_node_id"):
                found[row["remote_node_id"]] = (
                    new_remote, "folder", {"type": "folder"})
            continue
        row = by_file.get(base + old)
        sha1 = change.get("sha1")
        if (row and row.get("remote_node_id") and sha1 and row.get("sha1")
                and str(sha1).lower() == str(row["sha1"]).lower()):
            size = change.get("size")
            found[row["remote_node_id"]] = (new_remote, "file", {
                "type": "file", "sha1": sha1, "size": size,
                "claimed_size": size, "mtime": None,
                "node_id": row["remote_node_id"]})
    return found


class _Ctx:
    def __init__(self, mapping, db, cache, exclusions, dry_run, verbose,
                 opts, source_root, config_path, delete=False):
        self.mapping = mapping
        self.db = db
        self.cache = cache
        self.exclusions = exclusions
        self.dry_run = dry_run
        self.verbose = verbose
        self.opts = opts
        self.source_root = source_root
        self.config_path = config_path
        self.delete = bool(delete)
        self.delete_queue = None
        # Remote folders known to be missing on Proton; one is created only
        # when a file has to be sent into it.
        self.absent = set()
        # Local folder whose whole subtree was cleared by the mass-delete guard.
        self.gone_root = None
        self._children = None
        # Proton folder -> listing taken by the walk at the start of the pass.
        # _list hands each one out once, so a folder is still listed once.
        self.prelisted = {}
        # A scoped pass: the local folders to list (the dirty ones and their
        # ancestors); None lists every folder. ``looked`` counts the folders
        # listed.
        self.wanted = None
        self.looked = 0
        # True during a scoped pass, also before ``wanted`` is known (the
        # moves run first); the local folders a move was attempted in.
        self.scoped = False
        self.moved_parents = set()
        # The caller's report (see sync_mapping).
        self.report = {}
        # Local folders deleted here and brought back this pass because
        # deletions are off: what they held comes back in the same pass.
        self.restored_dirs = set()
        # Proton folder -> local files sent into it this pass: each folder is
        # listed once at the end (see _relist_sent).
        self.sent_to = {}


def _context(mapping, config_path, cache, exclusions, dry_run, verbose,
             allow_mass_delete, source_root, global_ex=None, delete=False):
    opts = _ps.build_delete_opts(
        mapping, source_root, global_ex=global_ex,
        allow_mass_delete=allow_mass_delete, verbose=verbose)
    db = syncdb.SyncDB(syncdb.database_path(config_path))
    return _Ctx(mapping, db, cache, exclusions, dry_run, verbose, opts,
                source_root, config_path, delete=delete)


# ── Renames and moves ────────────────────────────────────────────────────────
# Done once at the start of a pass: a file or folder renamed or moved on one
# side is renamed or moved on the other, with the same Proton node, so nothing
# is uploaded, downloaded or trashed for it. Anything not clearly a move is left
# to the normal pass, which uploads, downloads and (when allowed) trashes.


def _mapping_rows(ctx):
    """File rows and folder rows below the mapping folder. The folder itself
    is not included, so the mapping root is never moved."""
    prefix = ctx.source_root.rstrip(os.sep) + os.sep
    files = [r for r in ctx.db.rows() if r["local_path"].startswith(prefix)]
    folders = [r for r in ctx.db.folders() if r["local_path"].startswith(prefix)]
    return files, folders


def _note_link(ctx, path):
    """A symbolic link left aside: counted for the mapping's summary line, the
    same list and the same detail line as an upload mapping. Proton holds no
    links: the CLI refuses them, so they exist only here. Counted once per
    pass, where the whole local tree is walked (see _sync_dir and
    _local_dirty)."""
    _ps._LINKS_SKIPPED.append(path)
    if ctx.verbose:
        print(_("    ⏭  symbolic link not sent: {p} → {t}").format(
            p=path, t=_ps._link_target(path)))


def _name_ignored(ctx, name):
    return _ps._name_excluded(ctx.exclusions, name) or _is_conflict_copy(name)


def _local_for_remote(ctx, remote_root, remote_path):
    """Local path of a Proton path, or None when it is outside the mapping or
    has an excluded or conflict-copy name."""
    base = remote_root.rstrip("/") + "/"
    if not remote_path.startswith(base):
        return None
    parts = remote_path[len(base):].split("/")
    if not all(parts) or any(_name_ignored(ctx, p) for p in parts):
        return None
    return os.path.join(ctx.source_root, *parts)


def _remote_for_local(ctx, remote_root, local_path):
    rel = os.path.relpath(local_path, ctx.source_root)
    if rel == "." or rel.startswith(".."):
        return None
    return remote_root.rstrip("/") + "/" + rel.replace(os.sep, "/")


def _walk_remote(ctx, remote_root, files, folders):
    """List every Proton folder of the mapping once and keep the listings for
    _list. Returns {node id: (remote path, type, listing entry)}.

    Only runs when a row has a node id; without ids nothing can be told from
    a listing. A folder that cannot be listed is left to the normal pass."""
    if not any(r.get("remote_node_id") for r in files + folders):
        return {}
    found = {}
    pending = [remote_root]
    while pending:
        folder = pending.pop()
        listing = _ps.get_remote_listing(folder, verbose=ctx.verbose)
        if not listing.ok:
            continue
        ctx.prelisted[folder] = listing
        for name, info in listing.items():
            if _ps._name_excluded(ctx.exclusions, name):
                continue
            path = folder.rstrip("/") + "/" + name
            if info.get("node_id"):
                found[info["node_id"]] = (path, info.get("type"), info)
            if info.get("type") == "folder":
                pending.append(path)
    return found


def _drop_prelisted(ctx, *paths):
    """Forget the walk's listings at or under these Proton paths and of their
    parents: a move or rename changed them."""
    for path in paths:
        path = path.rstrip("/")
        parent = posixpath.dirname(path)
        for key in list(ctx.prelisted):
            if key == path or key == parent or key.startswith(path + "/"):
                del ctx.prelisted[key]


class _LocalScan:
    """Files below the mapping folder by inode, read once and only when a
    synced row has vanished."""

    def __init__(self, ctx):
        self.ctx = ctx
        self._by_inode = None
        self._sha1 = {}

    def at(self, inode):
        if self._by_inode is None:
            self._by_inode = {}
            for parent, dirs, names in os.walk(self.ctx.source_root):
                dirs[:] = [d for d in dirs if not _name_ignored(self.ctx, d)]
                for name in names:
                    if _name_ignored(self.ctx, name):
                        continue
                    path = os.path.join(parent, name)
                    try:
                        self._by_inode.setdefault(os.lstat(path).st_ino, []).append(path)
                    except OSError:
                        continue
        return self._by_inode.get(inode, ())

    def same(self, path, sha1):
        if path not in self._sha1:
            try:
                self._sha1[path] = _ps._local_sha1(path)
            except OSError:
                self._sha1[path] = None
        return self._sha1[path] == sha1


def _local_file_moves(ctx, files, scan):
    """{old path: new path} for synced files that are gone from their place
    and are here under another name: an unrecorded file with the same inode
    and the same SHA-1. A new path is used once."""
    vanished = [r for r in files
                if r.get("state") == "synced" and r.get("sha1")
                and r.get("local_inode") is not None
                and not os.path.lexists(r["local_path"])]
    found, used = {}, set()
    for row in sorted(vanished, key=lambda r: r["local_path"]):
        for path in scan.at(row["local_inode"]):
            if path in used or ctx.db.get(path) is not None:
                continue
            # The scan is from the start of the pass: a folder renamed since
            # may have taken this path away. The next pass finds the file.
            if os.path.lexists(path) and scan.same(path, row["sha1"]):
                used.add(path)
                found[row["local_path"]] = path
                break
    return found


def _local_folder_moves(ctx, folders, files, file_moves):
    """{old folder: new folder} for folders gone from their place whose synced
    files all came back at the same relative place under one new folder."""
    found = {}
    for row in folders:
        old = row["local_path"]
        if not (row.get("local_seen") and row.get("remote_seen")):
            continue
        if os.path.lexists(old):
            continue
        under = [r for r in files if r["local_path"].startswith(old + os.sep)]
        if not under or any(r.get("state") != "synced" for r in under):
            continue
        targets = set()
        for r in under:
            new = file_moves.get(r["local_path"])
            rel = os.path.relpath(r["local_path"], old)
            if new is None or not new.endswith(os.sep + rel):
                break
            targets.add(new[:-len(rel) - 1])
        else:
            if len(targets) != 1:
                continue
            new = targets.pop()
            if (new != old and os.path.isdir(new) and new != ctx.source_root
                    and ctx.db.get_folder(new) is None
                    and _local_inside_mapping(ctx, new)):
                found[old] = new
    return found


def _local_inside_mapping(ctx, path):
    rel = os.path.relpath(path, ctx.source_root)
    if rel == "." or rel.startswith(".."):
        return False
    return not any(_name_ignored(ctx, p) for p in rel.split(os.sep))


def _remote_moves(ctx, remote_root, remote, rows, kind):
    """{row path: (new local path, new Proton path)} for rows whose node is now
    at another place inside the mapping. A file only counts when the listing
    says its content is the one last synced."""
    found = {}
    for row in rows:
        hit = remote.get(row.get("remote_node_id") or "")
        if not hit:
            continue
        path, rtype, info = hit
        if path == row["remote_path"]:
            continue
        if kind == "file":
            if (row.get("state") != "synced" or rtype not in (None, "file")
                    or _remote_changed_since(info, row) is not False):
                continue
        elif not (row.get("local_seen") and row.get("remote_seen")
                  and rtype == "folder"):
            continue
        new = _local_for_remote(ctx, remote_root, path)
        if new is not None:
            found[row["local_path"]] = (new, path)
    return found


def _tried(old, tried):
    return any(old == t or old.startswith(t + os.sep) for t in tried)


def _next_move(ctx, remote_root, remote, scan, tried):
    """The next item to move: folders first, shallowest first. Returns
    (kind, old path, mine, theirs) or None. ``mine`` is the new local path
    when it was moved here, ``theirs`` is (new local, new Proton path) when
    it was moved on Proton."""
    files, folders = _mapping_rows(ctx)
    mine_files = _local_file_moves(ctx, files, scan)
    mine_folders = _local_folder_moves(ctx, folders, files, mine_files)
    sets = (
        ("folder", mine_folders, _remote_moves(ctx, remote_root, remote, folders, "folder")),
        ("file", mine_files, _remote_moves(ctx, remote_root, remote, files, "file")),
    )
    for kind, mine, theirs in sets:
        for old in sorted(set(mine) | set(theirs),
                          key=lambda p: (p.count(os.sep), p)):
            if not _tried(old, tried):
                return kind, old, mine.get(old), theirs.get(old)
    return None


def _apply_moves(ctx, remote_root, remote_side=None):
    """Apply what was renamed or moved on one side to the other, then let the
    normal pass run. A lost mount skips all of it.

    ``remote_side(ctx, remote_root, files, folders)`` gives the Proton side as
    {node id: (path, type, entry)}: the full walk by default, or a map built
    from the moves an events probe reported."""
    if ctx.opts.get("mount_lost"):
        return
    files, folders = _mapping_rows(ctx)
    remote = (remote_side or _walk_remote)(ctx, remote_root, files, folders)
    scan = _LocalScan(ctx)
    tried = []
    while True:
        step = _next_move(ctx, remote_root, remote, scan, tried)
        if step is None:
            return
        kind, old, mine, theirs = step
        tried.append(old)
        if mine and theirs:
            if mine == theirs[0]:
                _update_row(ctx, kind, old, mine, theirs[1])
            else:
                _both_moved(ctx, kind, old, mine, theirs)
        elif mine:
            _moved_here(ctx, remote_root, remote, kind, old, mine)
        else:
            _moved_on_proton(ctx, kind, old, theirs[0], theirs[1])


def _update_row(ctx, kind, old, new, remote_path):
    """The same move on both sides: both are in place, only the row changes."""
    if ctx.dry_run:
        return
    if kind == "folder":
        row = ctx.db.get_folder(old)
        ctx.db.move_tree(old, new, row["remote_path"], remote_path)
    else:
        ctx.db.move_file_row(old, new, remote_path)


def _both_moved(ctx, kind, old, mine, theirs):
    print("  ℹ  [moved] " + _(
        "{old}: renamed to {a} here and to {b} on Proton. Both names are "
        "kept and nothing is moved or deleted; the old entry is dropped from "
        "the sync list.").format(old=old, a=mine, b=theirs[1]))
    if ctx.dry_run:
        return
    if kind == "folder":
        ctx.db.forget_tree(old)
    else:
        ctx.db.delete(old)


def _remote_entry(ctx, remote_path):
    """(listed, entry): ``listed`` is False when the walk did not list the
    folder that holds this path."""
    listing = ctx.prelisted.get(posixpath.dirname(remote_path))
    if listing is None:
        return False, None
    return True, listing.get(posixpath.basename(remote_path))


def _list_parents(ctx, *folders):
    """In a scoped pass the walk did not list anything: list the Proton
    folders a move touches into ``prelisted`` (each is still handed out once
    by _list). False when one cannot be listed."""
    for folder in folders:
        if folder in ctx.prelisted:
            continue
        listing = _ps.get_remote_listing(folder, verbose=ctx.verbose)
        if not listing.ok:
            return False
        ctx.prelisted[folder] = listing
    return True


def _moved_here(ctx, remote_root, remote, kind, old, new):
    """Renamed or moved here: do the same on Proton, move first, then rename."""
    row = ctx.db.get_folder(old) if kind == "folder" else ctx.db.get(old)
    old_remote = row["remote_path"]
    new_remote = _remote_for_local(ctx, remote_root, new)
    if new_remote is None:
        return
    wanted = "folder" if kind == "folder" else "file"
    old_parent, old_name = posixpath.split(old_remote)
    new_parent, new_name = posixpath.split(new_remote)
    if ctx.scoped and not _list_parents(ctx, old_parent, new_parent):
        return                  # cannot check the names: the normal pass decides
    if _remote_entry(ctx, new_remote)[1] is not None:
        return                  # the name is taken on Proton: the normal pass decides
    listed, entry = _remote_entry(ctx, old_remote)
    if listed and (entry is None
                   or (entry.get("type") or "file") != wanted
                   or (row.get("remote_node_id") and entry.get("node_id")
                       and entry["node_id"] != row["remote_node_id"])):
        return                  # no longer there on Proton: the normal pass decides
    if ctx.scoped:
        # A move is attempted: both local parents are looked at afterwards.
        ctx.moved_parents.add(os.path.dirname(old))
        ctx.moved_parents.add(os.path.dirname(new))
    ok = True
    if not ctx.dry_run and old_parent != new_parent:
        ok = _ps.ensure_remote_path(new_parent)
    if ok and old_parent != new_parent:
        ok = _ps.remote_move([old_remote], new_parent, dry_run=ctx.dry_run)
    if ok and old_name != new_name:
        ok = _ps.remote_rename(new_parent + "/" + old_name, new_name,
                               dry_run=ctx.dry_run)
    if ctx.dry_run:
        return
    _drop_prelisted(ctx, old_remote, new_remote)
    if not ok:
        return
    if kind == "folder":
        for known in [k for k in _ps._REMOTE_KNOWN
                      if k == old_remote or k.startswith(old_remote + "/")]:
            _ps._REMOTE_KNOWN.discard(known)
        ctx.db.move_tree(old, new, old_remote, new_remote)
    else:
        ctx.db.move_file_row(old, new, new_remote)
    for node_id, (path, rtype, info) in list(remote.items()):
        if path == old_remote or path.startswith(old_remote + "/"):
            remote[node_id] = (new_remote + path[len(old_remote):], rtype, info)
    print("  ℹ  [moved] " + _(
        "{old} -> {new}: renamed here, renamed on Proton too, nothing "
        "uploaded.").format(old=old, new=new))


def _moved_on_proton(ctx, kind, old, new, new_remote):
    """Renamed or moved on Proton: do the same here with os.rename."""
    present = os.path.isdir(old) if kind == "folder" else os.path.isfile(old)
    if not present or os.path.lexists(new):
        return                  # nothing to rename, or the name is taken here
    if ctx.dry_run:
        print("  ℹ  [moved] " + _(
            "[DRY-RUN] {old} -> {new}: would rename here, it was renamed on "
            "Proton.").format(old=old, new=new))
        return
    try:
        os.makedirs(os.path.dirname(new), exist_ok=True)
        os.rename(old, new)
    except OSError as exc:
        print("  ❌ [move-failed] " + _(
            "{old} was renamed on Proton but could not be renamed here to "
            "{new} ({e}); nothing was changed here.").format(
                old=old, new=new, e=exc))
        _ps._RUN.add("files_failed")
        return
    _update_row(ctx, kind, old, new, new_remote)
    print("  ℹ  [moved] " + _(
        "{old} -> {new}: renamed on Proton, renamed here too, nothing "
        "downloaded.").format(old=old, new=new))


def _sync_file(local_file, remote_parent, ctx):
    if not ctx.dry_run and not _ps.ensure_remote_path(remote_parent):
        return False
    listing = _ps.get_remote_listing(remote_parent, verbose=ctx.verbose)
    if not listing.ok:
        print("  ⚠  [list-skipped] " + _(
            "Could not list {p} — file skipped this pass "
            "(nothing sent, nothing deleted).").format(p=remote_parent))
        _ps._RUN.add("folders_listing_failed")
        return False
    name = os.path.basename(local_file)
    return _reconcile_file(local_file, remote_parent, listing.get(name), ctx)


def _list(ctx, folder):
    """The listing of a Proton folder: the one the walk took at the start of
    the pass (once), else a new call."""
    listing = ctx.prelisted.pop(folder, None)
    if listing is not None:
        return listing
    return _ps.get_remote_listing(folder, verbose=ctx.verbose)


def _remote_folder(local_dir, remote_parent, ctx):
    """Remote directory this local directory lists."""
    parent = (remote_parent or "").rstrip("/")
    name = os.path.basename(os.path.normpath(local_dir))
    return parent + "/" + name if parent else "/" + name


def _sync_dir(local_dir, remote_parent, ctx, remote_info=None,
              parent_listed=False):
    """List this folder even when the one-way fingerprint is unchanged.

    ``parent_listed`` says the caller just listed the parent: a ``remote_info``
    of None then means the parent does not contain this folder."""
    remote_folder = _remote_folder(local_dir, remote_parent, ctx)
    if (ctx.wanted is not None and local_dir not in ctx.wanted
            and not (parent_listed and remote_info is None)
            and ctx.db.get_folder(local_dir) is not None):
        return True             # clean in a scoped pass: no call, nothing to report
    ctx.looked += 1
    print("📂 " + local_dir)
    listing = None
    gone = False
    if (remote_info is None and parent_listed
            and _seen_here_before(local_dir, ctx)):
        # Both sides had this folder; now Proton does not. Deleted there.
        if not _may_follow_deletion(local_dir, remote_folder, ctx):
            return False
        gone = True
        listing = _ps.RemoteListing()
        ctx.absent.add(remote_folder)
        _ps._REMOTE_KNOWN.discard(remote_folder)
    elif remote_info is None and ctx.db.has_synced_under(local_dir):
        if parent_listed:
            _report_folder_gone(local_dir, remote_folder, ctx)
            return False
        # Top folder of the pass: its own listing tells whether it exists.
        listing = _list(ctx, remote_folder)
        if not listing.ok and _ps._missing_node_error(listing.error):
            _report_folder_gone(local_dir, remote_folder, ctx)
            return False
        if listing.ok:
            _ps._remember_remote(remote_folder)
    if (not parent_listed and not ctx.dry_run
            and os.path.normpath(local_dir) == os.path.normpath(ctx.source_root)):
        # The mapping's folder is there again (brought back from the Proton
        # trash, say): the note of an earlier pass no longer holds.
        ctx.db.delete_meta(needs_reset_key(local_dir))
    if listing is None or listing.ok:
        if not gone and not ctx.dry_run:
            if not _ps.ensure_remote_path(remote_folder):
                return False
            _now_present(remote_folder, ctx)
        if listing is None:
            listing = _list(ctx, remote_folder)
    if not listing.ok:
        print("  ⚠  [list-skipped] " + _(
            "Could not list {p} — folder skipped this pass "
            "(nothing sent, nothing deleted).").format(p=remote_folder))
        _ps._RUN.add("folders_listing_failed")
        return False
    if not gone:
        _remember_folder(local_dir, remote_folder, remote_info, ctx)

    try:
        entries = list(os.scandir(local_dir))
    except OSError as exc:
        _ps._note_unreadable(local_dir, exc)
        return False

    local_names = set()
    dir_failed = False
    all_children = True
    outer_queue, ctx.delete_queue = ctx.delete_queue, []
    my_queue = ctx.delete_queue
    n_files = 0
    for entry in entries:
        if _ps._name_excluded(ctx.exclusions, entry.name):
            continue
        local_names.add(entry.name)
        if _is_conflict_copy(entry.name):
            continue
        if entry.is_symlink():
            # Left aside; its name stays in local_names, so an ordinary item
            # of that name on Proton is neither downloaded over it nor
            # trashed. Counted here in a full listing only: a pass started by
            # events counts the links in _local_dirty, which walks the whole
            # local tree, while this one sees only some folders.
            if not ctx.scoped:
                _note_link(ctx, entry.path)
            continue
        if entry.is_dir(follow_symlinks=False):
            if not _sync_dir(entry.path, remote_folder, ctx,
                             listing.get(entry.name), parent_listed=True):
                all_children = False
        elif entry.is_file(follow_symlinks=False):
            # The CLI refuses links, as upload mappings do since 1.22.1: left aside.
            n_files += 1
            if not _reconcile_file(
                    entry.path, remote_folder, listing.get(entry.name), ctx):
                dir_failed = True

    ctx.delete_queue = outer_queue
    if not _flush_deletions(my_queue, n_files, remote_folder, ctx):
        dir_failed = True
    if not _remote_only(local_dir, remote_folder, listing, local_names, ctx):
        dir_failed = True
    _forget_vanished(local_dir, local_names, listing, ctx)

    complete = all_children and not dir_failed
    if gone:
        _finish_gone_dir(local_dir, remote_folder, ctx)
        return complete
    if ctx.cache is not None and not ctx.dry_run and complete:
        excl_fp = ctx.exclusions.fingerprint() if ctx.exclusions else None
        signature = _ps._local_signature(local_dir, remote_folder, excl_fp)
        if signature is not None:
            ctx.cache.update(local_dir, signature, subtree_complete=True)
            ctx.cache.maybe_save()
    return complete


def _report_folder_gone(local_dir, remote_folder, ctx):
    """This folder is missing on Proton while the database still has synced
    files under it. It was renamed or removed as a whole, so nothing under it
    is deleted, uploaded or recreated on this pass.

    When it is the mapping's own folder, the mapping is noted as needing a
    reset: that is the way out, as the line says (forget_mapping)."""
    if os.path.normpath(local_dir) == os.path.normpath(ctx.source_root):
        print("  ⚠  [folder-missing] " + _(
            "{p}: the Proton folder of this mapping no longer exists, so "
            "nothing was changed here. To recreate it from the files here: "
            "select the mapping in the editor and press “♻ Reset mapping”. "
            "If the mapping is no longer wanted: remove it.").format(p=local_dir))
        if not ctx.dry_run:
            ctx.db.set_meta(needs_reset_key(local_dir), "1")
        # The same count as a one-way mapping whose Proton folder is gone:
        # one finding, one name in the summary, whatever the mode.
        _ps._RUN.add("destinations_missing")
    else:
        print("  ⚠  [folder-missing] " + _(
            "{p}: this folder no longer exists on Proton. "
            "To be safe, nothing was changed in it here.").format(p=local_dir))
        _ps._RUN.add("deletions_refused")
    _mark_remote_missing(local_dir, remote_folder, ctx)


def needs_reset_key(source):
    """The meta key set when a mapping's own Proton folder was found missing."""
    return "needs_reset:" + os.path.normpath(source)


def needs_reset(config_path, source):
    """True when the last pass found this mapping's Proton folder missing.
    Read only: no database is created for a file that has none."""
    path = syncdb.database_path(config_path)
    if not os.path.isfile(path):
        return False
    db = syncdb.SyncDB(path)
    try:
        return db.get_meta(needs_reset_key(source)) is not None
    finally:
        db.close()


def _identity_key(source):
    return "identity:" + os.path.normpath(source)


def _identity_of(mapping):
    """What the memory of a mapping belongs to: its Proton folder. The account
    is checked for the whole pass by the engine's account guard."""
    return _remote_folder(mapping.get("source") or "",
                          mapping.get("dest_parent") or "", None)


def _identity_from_rows(db, source):
    """The Proton folder a memory written before identities were recorded
    belongs to, read from its own rows; None when it has no row."""
    base = os.path.normpath(source)
    row = db.get_folder(base)
    if row and row.get("remote_path"):
        return row["remote_path"].rstrip("/")
    prefix = base + os.sep
    for row in db.rows():
        path = row["local_path"]
        if path.startswith(prefix) and row.get("remote_path"):
            rel = os.path.relpath(path, base).replace(os.sep, "/")
            remote = row["remote_path"].rstrip("/")
            if remote.endswith("/" + rel):
                return remote[:-(len(rel) + 1)]
    return None


def check_identity(config_path, mapping, dry_run=False):
    """Make sure the memory of this mapping belongs to it, as the cache of an
    upload mapping does: each cache entry holds its Proton folder, and an
    entry for another one is not used.

    The memory records the Proton folder it was built for. When the mapping
    now points elsewhere, that memory describes another pair of folders: it
    is forgotten, and the pass brings both sides together as for a new
    mapping (same content on both sides: nothing is transferred; nothing is
    deleted). Returns False on a dry run that would forget: that mapping is
    not simulated further, its memory being wrong for it."""
    source = mapping.get("source") or ""
    current = _identity_of(mapping)
    db = syncdb.SyncDB(syncdb.database_path(config_path))
    try:
        stored = db.get_meta(_identity_key(source))
        if stored is None:
            stored = _identity_from_rows(db, source)
        if stored is None or stored == current:
            if not dry_run:
                db.set_meta(_identity_key(source), current)
            return True
        if dry_run:
            print("  ⇄ [destination-changed] " + _(
                "[DRY-RUN] {s}: its Proton destination changed ({o} → {n}). A "
                "real pass would forget what this two-way mapping remembered "
                "and bring both sides together without deleting anything; it "
                "is not simulated further.").format(s=source, o=stored, n=current))
            return False
        db.forget_tree(os.path.normpath(source))
        db.delete_meta(needs_reset_key(source))
        db.set_meta(_identity_key(source), current)
    finally:
        db.close()
    print("  ⇄ [destination-changed] " + _(
        "{s}: its Proton destination changed ({o} → {n}). What this two-way "
        "mapping remembered belongs to the old destination and is forgotten; "
        "this pass brings both sides together without deleting anything.").format(
            s=source, o=stored, n=current))
    return True


def forget_mapping(config_path, source):
    """Forget what the database remembers of this mapping: its file and folder
    rows, and the note that it needs a reset.

    The next pass is then a first pass: it lists both sides whole, sends what
    is only here, downloads what is only on Proton and deletes nothing, as
    nothing is known to have been deleted. Used by a reset, after an accepted
    change of Proton account, and when the destination changed."""
    path = syncdb.database_path(config_path)
    if not os.path.isfile(path):
        return
    db = syncdb.SyncDB(path)
    try:
        db.forget_tree(os.path.normpath(source))
        db.delete_meta(needs_reset_key(source))
    finally:
        db.close()


def _mark_remote_missing(local_dir, remote_folder, ctx):
    """remote_seen = 0, so a later interface can list these folders.

    local_seen keeps what an earlier pass saw; a folder with no row yet gets
    0, so a refusal never becomes a baseline for a later deletion."""
    if ctx.dry_run:
        return
    known = ctx.db.get_folder(local_dir) or {}
    ctx.db.upsert_folder({
        "local_path": local_dir,
        "remote_path": known.get("remote_path") or remote_folder,
        "remote_node_id": known.get("remote_node_id"),
        "local_seen": known.get("local_seen") or 0,
        "remote_seen": 0,
    })


def _now_present(remote_folder, ctx):
    """The folder and its parents exist on Proton now."""
    parts = remote_folder.strip("/").split("/")
    for i in range(1, len(parts) + 1):
        ctx.absent.discard("/" + "/".join(parts[:i]))


def _seen_here_before(local_dir, ctx):
    """A folder row with local_seen: this folder was on both sides once."""
    row = ctx.db.get_folder(local_dir)
    return bool(row and row.get("local_seen"))


def _synced_files_under(local_dir, ctx):
    found = []
    for parent, dirs, files in os.walk(local_dir):
        dirs[:] = [d for d in dirs if not _ps._name_excluded(ctx.exclusions, d)]
        for name in files:
            if _ps._name_excluded(ctx.exclusions, name):
                continue
            path = os.path.join(parent, name)
            row = ctx.db.get(path)
            if row and row.get("state") == "synced":
                found.append(path)
    return found


def _may_follow_deletion(local_dir, remote_folder, ctx):
    """False when this folder, gone from Proton, must be left as it is.

    Needs the pass's --delete and the mapping's allow_delete. Only local files
    are deleted, so the Proton-side checks of _can_trash do not apply; a lost
    mount does. The mass-delete thresholds count the files of the whole tree
    once, at its top folder."""
    if not _deletion_switched_on(ctx) or ctx.opts.get("mount_lost"):
        _report_folder_gone(local_dir, remote_folder, ctx)
        return False
    root = ctx.gone_root
    if root and (local_dir == root or local_dir.startswith(root.rstrip(os.sep) + os.sep)):
        return True
    files = _synced_files_under(local_dir, ctx)
    if _refusing_mass_delete(files, len(files), remote_folder, ctx):
        _report_local_refusal(len(files), len(files), remote_folder, ctx)
        _mark_remote_missing(local_dir, remote_folder, ctx)
        return False
    ctx.gone_root = local_dir
    return True


def _finish_gone_dir(local_dir, remote_folder, ctx):
    """After a folder deleted on Proton was walked.

    A file that won was sent again, so the folder is back on Proton: it is
    remembered. Otherwise the folder is removed here with rmdir only, so
    anything still in it (an excluded name, a conflict copy, a file that
    could not be deleted) keeps it; its rows go when it is gone."""
    if ctx.dry_run:
        return
    if remote_folder not in ctx.absent:
        _remember_folder(local_dir, remote_folder, None, ctx)
        return
    try:
        os.rmdir(local_dir)
    except OSError:
        return
    ctx.db.forget_tree(local_dir)
    ctx.absent.discard(remote_folder)
    print("[removed] " + _("empty folder removed, it was deleted on Proton: "
                           "{p}").format(p=local_dir))


def _forget_vanished(local_dir, local_names, listing, ctx):
    """Forget the rows of a subfolder that is gone on both sides."""
    if ctx.dry_run:
        return
    if ctx._children is None:
        ctx._children = {}
        for row in ctx.db.folders():
            path = row["local_path"]
            ctx._children.setdefault(
                os.path.normpath(os.path.dirname(path)), []).append(path)
    for path in ctx._children.get(os.path.normpath(local_dir), ()):
        name = os.path.basename(path)
        if name in local_names or name in listing or os.path.lexists(path):
            continue
        ctx.db.forget_tree(path)


def _remember_folder(local_dir, remote_folder, remote_info, ctx):
    """Baseline row for a folder seen on both sides (no deletion logic yet)."""
    if ctx.dry_run:
        return
    node_id = remote_info.get("node_id") if isinstance(remote_info, dict) else None
    if not node_id:
        node_id = (ctx.db.get_folder(local_dir) or {}).get("remote_node_id")
    ctx.db.upsert_folder({
        "local_path": local_dir,
        "remote_path": remote_folder,
        "remote_node_id": node_id,
        "local_seen": 1,
        "remote_seen": 1,
    })


def _remote_only(local_dir, remote_folder, listing, local_names, ctx):
    gone = []
    restores = []
    excluded = []
    ok = True
    for name, info in listing.items():
        if name in local_names:
            continue
        if _ps._name_excluded(ctx.exclusions, name):
            # Never downloaded. Trashed on Proton only when the database knows
            # it, i.e. it went through this mapping before being excluded, as
            # an upload mapping prunes the copy of an excluded name; unless
            # the mapping keeps its own exclusions on Proton (excluded_remote
            # "keep", never for a global exclusion). A name the database does
            # not know may come from another device: left alone.
            local_path = os.path.join(local_dir, name)
            if (not _ps._keep_excluded_remote(name, ctx.opts)
                    and ctx.db.knows_tree(local_path)):
                excluded.append(
                    (local_path, remote_folder.rstrip("/") + "/" + name))
            continue
        local_path = os.path.join(local_dir, name)
        remote_path = remote_folder.rstrip("/") + "/" + name
        rtype = info.get("type") if isinstance(info, dict) else None
        if rtype == "folder":
            handled = _folder_deleted_here(local_path, remote_path, listing, ctx)
            if handled is not None:
                if not handled:
                    ok = False
                continue
            if not ctx.dry_run:
                os.makedirs(local_path, exist_ok=True)
            if ctx.wanted is not None:
                ctx.wanted.add(local_path)      # brought back here: list it
            if not _sync_dir(local_path, remote_folder, ctx, info):
                ok = False
            continue
        if rtype in _DOC_TYPES:
            _mark_document(local_path, remote_path, info, ctx)
            continue
        row = ctx.db.get(local_path)
        if row and row.get("state") == "synced":
            if _in_restored_dir(ctx, local_path):
                # Its folder was deleted here and comes back now (deletions
                # off): the folder's line said so, the file comes with it.
                restores.append((local_path, remote_path, info))
            elif _remote_changed_since(info, row) is False:
                gone.append((local_path, remote_path, info, row))
            else:
                # Removed here, but the Proton copy changed after the last
                # sync, or the listing cannot tell. The newer copy comes back.
                print("[restore] " + _(
                    "deleted here but changed on Proton since, downloading "
                    "it again: {p}").format(p=local_path))
                restores.append((local_path, remote_path, info))
        elif row and row.get("state") == "pending-down":
            # Deleted here on an earlier pass that had deletions off. A pass
            # with deletions now sends it to the Proton trash, as it would
            # have done then, provided the Proton copy did not change since
            # (it would otherwise come back: the newer copy wins). Only a pass
            # without deletions brings it back.
            if (_deletion_switched_on(ctx)
                    and _remote_changed_since(info, row) is False):
                gone.append((local_path, remote_path, info, row))
            else:
                print("  ℹ  [restore] " + _(
                    "{p}: deleted here, but deletions are off for this pass; "
                    "it is downloaded again from Proton.").format(p=local_path))
                restores.append((local_path, remote_path, info))
        elif row and row.get("state") == "conflict":
            # The original was removed during a conflict. The Proton version
            # comes back under the original name; any conflict copy stays.
            print("  ℹ  [restore] " + _(
                "{p}: removed here while it waited on a conflict, so the "
                "Proton version is kept; it is downloaded again under this "
                "name.").format(p=local_path))
            restores.append((local_path, remote_path, info))
        else:
            restores.append((local_path, remote_path, info))

    if _refusing_mass_delete(gone + excluded, listing, remote_folder, ctx):
        _report_remote_refusal(len(gone) + len(excluded), len(listing),
                               remote_folder, ctx)
        # The rows stay as they are (synced): the next pass decides again
        # from scratch, so a refused deletion is never turned into a restore.
        return False

    for local_path, remote_path, info, row in gone:
        if _can_trash(ctx, remote_path):
            if _ps.remote_trash(
                    remote_path, permanent=False, dry_run=ctx.dry_run):
                if not ctx.dry_run:
                    ctx.db.delete(local_path)
            else:
                ok = False
        elif not _deletion_switched_on(ctx):
            # Deletion is simply off: the documented behaviour, the file
            # comes back on the next pass. Nothing waits for --delete, and
            # the row, no longer synced, brings its folder into that pass.
            _set_state(row, "pending-down", ctx)
            # Said now, not only when it comes back: whoever deleted it should
            # not wonder, until then, why Proton still has it.
            print("  ℹ  [restore] " + _(
                "{p}: deleted here, but deletions are off; it stays on Proton: "
                "a pass with deletions sends it to the Proton trash, a pass "
                "without brings it back.").format(p=local_path))
            if ctx.opts.get("mount_lost"):
                ok = False
        else:
            # A guard refused it (mount, source_kind, shared folder): the row
            # stays synced and the next pass decides again, so a refused
            # deletion is never turned into a restore.
            ctx.report["deletions_waiting"] = True
            _note_waiting(ctx, remote_folder)
            if ctx.opts.get("mount_lost"):
                ok = False

    if not _trash_excluded(excluded, remote_folder, ctx):
        ok = False

    for local_path, remote_path, info in restores:
        if not _download_over(local_path, remote_path, info, ctx):
            ok = False
    return ok


def _unchanged_subtree(local_dir, remote_dir, ctx):
    """("same", remote file paths), ("changed", None) or ("failed", None).

    "same": every item under the Proton folder is a file with a synced row
    that Proton has not changed since, or a folder with a row. Excluded names
    are ignored and go to the trash with the folder. Anything else (new,
    changed, a document) is "changed"."""
    listing = _list(ctx, remote_dir)
    if not listing.ok:
        return "failed", None
    files = []
    for name, info in listing.items():
        if _ps._name_excluded(ctx.exclusions, name):
            continue
        local_path = os.path.join(local_dir, name)
        remote_path = remote_dir.rstrip("/") + "/" + name
        rtype = info.get("type") if isinstance(info, dict) else None
        if rtype == "folder":
            base = ctx.db.get_folder(local_path)
            if not (base and base.get("local_seen") and base.get("remote_seen")):
                return "changed", None
            status, inner = _unchanged_subtree(local_path, remote_path, ctx)
            if status != "same":
                return status, None
            files.extend(inner)
        elif rtype in (None, "file"):
            row = ctx.db.get(local_path)
            if (not row or row.get("state") != "synced"
                    or _remote_changed_since(info, row) is not False):
                return "changed", None
            files.append(remote_path)
        else:
            return "changed", None
    return "same", files


def _folder_deleted_here(local_path, remote_path, parent_listing, ctx):
    """A folder that is on Proton but gone here, with both sides seen before.

    None: not a plain deletion here (no baseline, something changed on
    Proton, or deletions are off); the caller brings the folder back as before.
    True/False: handled, the result of the pass for this folder."""
    base = ctx.db.get_folder(local_path)
    if not (base and base.get("local_seen") and base.get("remote_seen")):
        return None
    status, files = _unchanged_subtree(local_path, remote_path, ctx)
    if status == "failed":
        print("  ⚠  [list-skipped] " + _(
            "Could not list {p} — folder skipped this pass "
            "(nothing sent, nothing deleted).").format(p=remote_path))
        _ps._RUN.add("folders_listing_failed")
        return False
    if status == "changed":
        print("  ℹ  [restore] " + _(
            "{p}: deleted here, but changed on Proton since; new or changed "
            "files are kept and the folder comes back.").format(p=local_path))
        return None
    if not _deletion_switched_on(ctx):
        if not _in_restored_dir(ctx, local_path):
            print("  ℹ  [restore] " + _(
                "{p}: deleted here, but deletions are off for this pass; it "
                "is downloaded again from Proton.").format(p=local_path))
        ctx.restored_dirs.add(local_path)
        return None
    total = len(parent_listing) - 1 + len(files)
    if _refusing_mass_delete(files, total, remote_path, ctx):
        _report_remote_refusal(len(files), total, remote_path, ctx)
        return False
    if not _can_trash(ctx, remote_path):
        # A guard refused: the rows stay, the next pass decides again.
        ctx.report["deletions_waiting"] = True
        _note_waiting(ctx, remote_path.rsplit("/", 1)[0])
        return not ctx.opts.get("mount_lost")
    if not _ps.remote_trash(remote_path, permanent=False, dry_run=ctx.dry_run):
        return False
    if not ctx.dry_run:
        ctx.db.forget_tree(local_path)
    return True


def _reconcile_file(local_path, remote_folder, remote_info, ctx):
    name = os.path.basename(local_path)
    remote_path = remote_folder.rstrip("/") + "/" + name
    if isinstance(remote_info, dict) and remote_info.get("type") in _DOC_TYPES:
        _mark_document(local_path, remote_path, remote_info, ctx)
        return True
    row = ctx.db.get(local_path)
    if row and row.get("state") == "conflict":
        return _resolve_conflict(local_path, remote_folder, remote_info, row, ctx)

    if not isinstance(remote_info, dict) or remote_info.get("type") not in (None, "file"):
        if row and row.get("state") == "synced":
            return _remote_gone(local_path, remote_folder, remote_info, row, ctx)
        return _upload(local_path, remote_folder, remote_info, ctx)

    # Read before the decision: what the row keeps is what was compared.
    seen = _snapshot(local_path)
    action, reason = _ps.download_decision(local_path, remote_info, row)
    if reason == "local-only":
        return _upload(local_path, remote_folder, remote_info, ctx)
    if action == "download":
        return _download_over(local_path, remote_path, remote_info, ctx)
    if action == "conflict":
        return _write_conflict(local_path, remote_path, remote_info, row, ctx)
    if not ctx.dry_run:
        _save_synced(local_path, remote_path, remote_info, ctx, seen)
    return True


def _remember(local_path, remote_path, state, ctx):
    """Record a state without claiming the upload already finished."""
    if ctx.dry_run:
        return
    row = ctx.db.get(local_path)
    if row:
        stored = dict(row)
        stored["state"] = state
        if remote_path:
            stored["remote_path"] = remote_path
        ctx.db.upsert(stored)
        return
    ctx.db.upsert({
        "local_path": local_path,
        "remote_path": remote_path,
        "remote_node_id": None,
        "sha1": None,
        "claimed_size": None,
        "claimed_mtime": None,
        "local_inode": None,
        "local_mtime": None,
        "state": state,
    })


def _upload(local_path, remote_folder, remote_info, ctx):
    if _is_web_marker(local_path):
        return True
    remote_path = remote_folder.rstrip("/") + "/" + os.path.basename(local_path)
    if remote_folder in ctx.absent and not ctx.dry_run:
        # The folder was deleted on Proton; this file won, so it comes back.
        if not _ps.ensure_remote_path(remote_folder):
            return False
        _now_present(remote_folder, ctx)
    _remember(local_path, remote_path, "pending-up", ctx)
    # Read BEFORE the send. A file saved again while the CLI is sending it
    # leaves the earlier version on Proton: the row must describe that one,
    # so the next pass sees a change made here and sends the newer version.
    # Read after the send, the row described the newer version as sent, and
    # the next pass brought the earlier one back over it.
    sent = None if ctx.dry_run else _snapshot(local_path)
    ok = _ps.upload_batch(
        [local_path], remote_folder, dry_run=ctx.dry_run, verbose=ctx.verbose,
        conflict_mode=ctx.mapping.get("conflict_mode", "replace"), relist=False)
    if not ctx.dry_run:
        ctx.sent_to.setdefault(remote_folder, set()).add(local_path)
    if not ok:
        _remember(local_path, remote_path, "error", ctx)
        return False
    if not ctx.dry_run:
        _save_synced(local_path, remote_path, remote_info, ctx, sent)
    return True


def _relist_sent(ctx):
    """List once each Proton folder that received a file this pass, so the
    memory of nodes holds the ids those files carry now. A replaced file is a
    new node on Proton: without this, the probe later saw the old one go to
    the trash and took it for a removal made elsewhere. Files are sent one at
    a time here, so the listing waits for the end of the pass instead of
    following each send.

    The rows take the ids the listing gives: the files sent (a new file has
    no id before the send, a replaced one gets a new one), and the folders
    listed there whose row has none yet (made by this pass). The moves made
    on Proton are recognised by those ids; without the listing, they came
    from the stream, which now sees the engine's own items as known."""
    sent, ctx.sent_to = ctx.sent_to, {}
    for folder in sorted(sent):
        listing = _ps._relist_after_upload(folder)
        if listing is None or not listing.ok:
            continue
        local_dir = os.path.dirname(next(iter(sent[folder])))
        for local_path in sorted(sent[folder]):
            row = ctx.db.get(local_path)
            info = listing.get(os.path.basename(local_path))
            node_id = info.get("node_id") if isinstance(info, dict) else None
            if row and node_id and row.get("remote_node_id") != node_id:
                row = dict(row)
                row["remote_node_id"] = node_id
                ctx.db.upsert(row)
        for name, info in listing.items():
            if not isinstance(info, dict) or info.get("type") != "folder":
                continue
            row = ctx.db.get_folder(os.path.join(local_dir, name))
            if row and not row.get("remote_node_id") and info.get("node_id"):
                row = dict(row)
                row["remote_node_id"] = info["node_id"]
                ctx.db.upsert_folder(row)


def _download_over(local_path, remote_path, remote_info, ctx):
    if ctx.dry_run:
        print("[download] " + _("[DRY-RUN] would download: {p}").format(p=local_path))
        return True
    parent = os.path.dirname(local_path) or "."
    temporary = tempfile.mkdtemp(prefix=".proton-sync-download-", dir=parent)
    try:
        fetched, skipped, reason = _fetch(remote_path, temporary)
        if skipped:
            _mark_document(local_path, remote_path, remote_info, ctx)
            return True
        if fetched is None:
            _download_failed(local_path, reason)
            return False
        _keep_remote_mtime(fetched, remote_info)
        # Read before it takes its place: a save made right after must show
        # as a change made here.
        received = _snapshot(fetched)
        os.replace(fetched, local_path)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    print("[download] " + _("downloaded {p}").format(p=local_path))
    _save_synced(local_path, remote_path, remote_info, ctx, received)
    return True


def _fetch(remote_path, directory):
    """Return (local path or None, skipped_document, reason).

    ``directory`` is a fresh, empty folder. The CLI normally writes the file
    under its remote name; if it picked another name, the one file it wrote
    is used. ``reason`` is the CLI's own message when nothing usable came
    back.
    """
    result = _ps.run_cli(
        ["filesystem", "download", "-f", "skip", remote_path, directory])
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    if "skipped:" in text:
        return None, True, ""
    if result.returncode != 0:
        return None, False, _cli_reason(result)
    name = os.path.basename(remote_path.rstrip("/"))
    path = os.path.join(directory, name)
    if os.path.isfile(path):
        return path, False, ""
    written = []
    for parent, _dirs, files in os.walk(directory):
        written.extend(os.path.join(parent, f) for f in files)
    if len(written) == 1:
        return written[0], False, ""
    return None, False, _cli_reason(result) or _(
        "the Proton CLI finished but wrote {n} files instead of one").format(
            n=len(written))


def _keep_remote_mtime(path, remote_info):
    """Give a downloaded file the modification time Proton has for it.

    CLI 0.9.0 writes downloads with the current time. Without a date in the
    listing the file stays as the CLI wrote it.
    """
    if not isinstance(remote_info, dict):
        return
    mtime = _ps._remote_mtime_seconds(remote_info.get("mtime"))
    if mtime is None:
        return
    try:
        os.utime(path, (os.stat(path).st_atime, mtime))
    except OSError:
        pass


def _cli_reason(result):
    """Last line the CLI printed on stderr, else stdout, kept short."""
    for stream in (result.stderr, result.stdout):
        lines = [line.strip() for line in (stream or "").splitlines() if line.strip()]
        if lines:
            reason = lines[-1]
            return reason if len(reason) <= 300 else reason[:297] + "..."
    return ""


def _download_failed(local_path, reason):
    if os.path.lexists(local_path):
        text = _("download failed, local file kept: {p}").format(p=local_path)
    else:
        text = _("could not download {p}").format(p=local_path)
    if reason:
        text += " — " + _("Proton CLI said: {r}").format(r=reason)
    print("  ❌ [download-failed] " + text)
    _ps._RUN.add("files_failed")


def _write_conflict(local_path, remote_path, remote_info, row, ctx):
    """Keep both: the Proton version is saved next to the local file.

    Each copy gets a fresh name, so an older conflict copy is never
    overwritten.
    """
    if ctx.dry_run:
        print("[conflict] " + _(
            "[DRY-RUN] both sides changed, would keep both: {p}").format(p=local_path))
        return True
    parent = os.path.dirname(local_path) or "."
    temporary = tempfile.mkdtemp(prefix=".proton-sync-download-", dir=parent)
    try:
        fetched, skipped, reason = _fetch(remote_path, temporary)
        if skipped:
            _mark_document(local_path, remote_path, remote_info, ctx)
            return True
        if fetched is None:
            _download_failed(local_path, reason)
            return False
        _keep_remote_mtime(fetched, remote_info)
        conflict_path = _conflict_path(local_path)
        os.replace(fetched, conflict_path)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    print("[conflict] " + _(
        "both sides changed. Your file is kept; the Proton version is saved "
        "as {c}").format(c=conflict_path))
    _conflict_help(local_path)
    _mark_conflict(local_path, remote_path, remote_info, row, ctx)
    return True


def _conflict_help(local_path):
    print("[conflict] " + _(
        "To finish: keep the version you want under the name {n} and delete "
        "the \"(proton conflict)\" copy. The next pass sends your choice to "
        "Proton.").format(n=os.path.basename(local_path)))


def _resolve_conflict(local_path, remote_folder, remote_info, row, ctx):
    """Finish a conflict once the person has picked a version.

    The row holds the Proton version from when the conflict was found.
    Nothing on Proton is replaced while a conflict copy is still here.
    """
    remote_path = remote_folder.rstrip("/") + "/" + os.path.basename(local_path)
    if not isinstance(remote_info, dict) or remote_info.get("type") not in (None, "file"):
        # The Proton copy is gone. The local file is the only one left.
        print("[conflict-resolved] " + _(
            "no Proton copy any more, sending yours: {p}").format(p=local_path))
        return _upload(local_path, remote_folder, remote_info, ctx)
    remote_sha = _ps._optional_sha1(remote_info.get("sha1"))
    if remote_sha:
        seen = _snapshot(local_path)
        if seen and seen["sha1"] == remote_sha:
            print("[conflict-resolved] " + _(
                "both versions are the same now: {p}").format(p=local_path))
            if not ctx.dry_run:
                _save_synced(local_path, remote_path, remote_info, ctx, seen)
            return True
    if _conflict_copies(local_path):
        print("[conflict] " + _(
            "waiting for you to choose a version: {p}").format(p=local_path))
        _conflict_help(local_path)
        return True
    if _remote_changed_since(remote_info, row) is False:
        print("[conflict-resolved] " + _(
            "conflict copy removed, sending your version: {p}").format(p=local_path))
        return _upload(local_path, remote_folder, remote_info, ctx)
    # Proton changed again after the conflict. Keep that version too.
    return _write_conflict(local_path, remote_path, remote_info, row, ctx)


def _trash_excluded(excluded, remote_folder, ctx):
    """Send to the Proton trash the copies of names excluded after they were
    synced. The local copy is never touched. Returns False when a trash
    failed, or when the mount was lost."""
    ok = True
    for local_path, remote_path in excluded:
        if _can_trash(ctx, remote_path):
            # The reason, then the usual trash line, which names the path.
            print("  ℹ  [excluded] " + _(
                "now excluded: its copy goes to the Proton trash."))
            if _ps.remote_trash(remote_path, permanent=False,
                                dry_run=ctx.dry_run):
                if not ctx.dry_run:
                    ctx.db.forget_tree(local_path)
            else:
                ok = False
        elif not _deletion_switched_on(ctx):
            print("  ℹ  [excluded] " + _(
                "{p}: now excluded, still on Proton; it goes to the Proton "
                "trash on a pass with deletions.").format(p=remote_path))
        else:
            # A guard refused it: the row stays, the next pass decides again.
            ctx.report["deletions_waiting"] = True
            _note_waiting(ctx, remote_folder)
            if ctx.opts.get("mount_lost"):
                ok = False
    return ok


def _remote_gone(local_path, remote_folder, remote_info, row, ctx):
    """The Proton copy was removed after the last sync.

    An edit made here since then wins and is sent again. An unchanged file
    is deleted here, only on a pass that allows deletions: its content is the
    version that was on Proton, which keeps it in its trash.
    """
    if _ps._local_differs_from_row(local_path, row) is not False:
        print("[restore] " + _(
            "removed on Proton but changed here since, sending it again: "
            "{p}").format(p=local_path))
        return _upload(local_path, remote_folder, remote_info, ctx)
    if not ctx.delete:
        print("[kept] " + _(
            "removed on Proton; local file kept because deletions are off "
            "for this pass: {p}").format(p=local_path))
        ctx.report["deletions_waiting"] = True
        _note_waiting(ctx, remote_folder)
        return True
    if ctx.delete_queue is not None:
        ctx.delete_queue.append(local_path)
        return True
    return _delete_here(local_path, ctx)


def _remote_changed_since(remote_info, row):
    """True, False, or None when the listing cannot tell."""
    if not isinstance(remote_info, dict) or not isinstance(row, dict):
        return None
    return _ps._remote_differs_from_row(
        _ps._claimed_size_of(remote_info),
        _ps._optional_sha1(remote_info.get("sha1")),
        _ps._remote_mtime_seconds(remote_info.get("mtime")),
        row)


def _delete_here(local_path, ctx):
    """Delete the local file: it was deleted on Proton.

    Only a file that is still the version last synced comes here (see
    _remote_gone and _synced_files_under), so its content is the one Proton
    put in its trash, which never empties itself. A file that cannot be
    deleted stays where it is, counts one failure and keeps its sync row.
    """
    if ctx.dry_run:
        print("[deleted] " + _(
            "[DRY-RUN] would delete here: {p}").format(p=local_path))
        return True
    try:
        os.remove(local_path)
    except OSError as exc:
        print("  ❌ [delete-failed] " + _(
            "could not delete here: {p} ({e})").format(p=local_path, e=exc))
        _ps._RUN.add("files_failed")
        return False
    ctx.db.delete(local_path)
    print("[deleted] " + _(
        "deleted here, it was deleted on Proton (look in the Proton trash to "
        "get it back): {p}").format(p=local_path))
    return True


def _flush_deletions(queue, local_count, remote_folder, ctx):
    """Delete here the files queued for one folder, unless the mass-delete
    guard refuses. Returns False when something stayed behind."""
    if not queue:
        return True
    if _refusing_mass_delete(queue, local_count, remote_folder, ctx):
        _report_local_refusal(len(queue), local_count, remote_folder, ctx)
        return False
    ok = True
    for local_path in queue:
        if not _delete_here(local_path, ctx):
            ok = False
    return ok


def _in_restored_dir(ctx, path):
    return any(path.startswith(d.rstrip(os.sep) + os.sep)
               for d in ctx.restored_dirs)


def _deletion_switched_on(ctx):
    return bool(ctx.delete and ctx.mapping.get("allow_delete"))


def _can_trash(ctx, remote_path):
    # Two switches, as for one-way mappings: the pass's --delete and the
    # mapping's allow_delete.
    if not ctx.delete or not ctx.mapping.get("allow_delete"):
        return False
    if (str(remote_path).startswith("/shared-with-me")
            and ctx.mapping.get("shared_delete_confirmed") is not True):
        return False
    if ctx.opts.get("mount_lost"):
        return False
    guard = ctx.opts.get("delete_guard")
    if guard is None:
        return False
    ok, reason = guard()
    if ok:
        return True
    ctx.opts["mount_lost"] = True
    print("  ⚠  [delete-guard] " + _(
        "mount check failed, remote file kept: {r}").format(r=reason))
    _ps._RUN.add("deletions_refused")
    return False


def _refusing_mass_delete(gone, total, remote_folder, ctx):
    """``total`` is the number of items the folder holds (a listing, or a count).

    The same rule in both directions, as for upload mappings: the guard in
    the Configuration decides, and so do --allow-mass-delete (the guard is
    then off for the whole pass) and --allow-mass-delete-in (off for the
    Proton folders it names). ``remote_folder`` is the Proton folder the
    refusal names, so the editor can offer to run the pass again for it.
    """
    if not gone or not ctx.opts.get("mass_delete_guard"):
        return False
    if remote_folder.rstrip("/") in ctx.opts.get("mass_delete_allowed_in", ()):
        return False
    n_remote = total if isinstance(total, int) else len(total)
    if not n_remote:
        return False
    max_min = ctx.opts.get("max_delete_min", 20)
    max_ratio = ctx.opts.get("max_delete_ratio", 0.5)
    return len(gone) >= max_min and len(gone) / n_remote > max_ratio


def _guard_limits(ctx):
    return ctx.opts.get("max_delete_min", 20), ctx.opts.get("max_delete_ratio", 0.5)


def _emit_refusal(n, total, remote_folder):
    # Machine line, not translated, as in proton_sync: the editor reads the
    # refused folder in it to offer a run limited to that folder.
    print(f"@@DELETE-GUARD\t{n}\t{total}\t{remote_folder.rstrip('/')}", flush=True)
    _ps._RUN.add("deletions_refused")


def _report_remote_refusal(n, total, remote_folder, ctx):
    max_min, max_ratio = _guard_limits(ctx)
    print("  ⚠  [delete-guard] " + _(
        "refusing to trash {n} of {t} remote item(s) in {p} "
        "(limit: at least {m} and more than {r:.0%}); nothing deleted there. "
        "To empty it on purpose: “▶ Run sync” with “Propagate "
        "deletions”, then “Allow this run”.").format(
            n=n, t=total, p=remote_folder, m=max_min, r=max_ratio))
    _emit_refusal(n, total, remote_folder)


def _report_local_refusal(n, total, remote_folder, ctx):
    max_min, max_ratio = _guard_limits(ctx)
    print("  ⚠  [delete-guard] " + _(
        "refusing to delete here {n} of {t} local file(s) deleted on Proton "
        "in {p} (limit: at least {m} and more than {r:.0%}); nothing deleted "
        "there. If this deletion is wanted: “▶ Run sync” with “Propagate "
        "deletions”, then “Allow this run”.").format(
            n=n, t=total, p=remote_folder, m=max_min, r=max_ratio))
    _emit_refusal(n, total, remote_folder)


def _snapshot(path):
    """What a file is right now: its SHA-1 and its stat, or None when it
    cannot be read. Taken before a file is sent or compared, so the row
    describes the content that was sent or compared, not a later save."""
    try:
        before = os.stat(path)
        sha = _ps._local_sha1(path)
        after = os.stat(path)
    except OSError:
        return None
    if (before.st_size, before.st_mtime) != (after.st_size, after.st_mtime):
        # Saved while it was read: the SHA-1 may be of a mix. The older stat
        # is kept, so the next pass finds the file changed and reads it again.
        after = before
    return {"sha1": sha, "size": after.st_size, "mtime": after.st_mtime,
            "inode": after.st_ino}


def _save_synced(local_path, remote_path, remote_info, ctx, known=None):
    """Record the file as in step with Proton.

    ``known`` is the snapshot taken before the send or the comparison. With
    it, the disk is not read again: a save made in between must not be
    recorded as the content Proton holds."""
    if known is None:
        known = _snapshot(local_path)
    if known is None:
        return
    sha = known["sha1"]
    # Local SHA-1, not the listing from before the upload. The remote copy
    # just received these bytes; storing the old claimed SHA-1 would look
    # like both sides changed on the next pass.
    claimed_size = known["size"]
    claimed_mtime = float(known["mtime"])
    node_id = None
    if isinstance(remote_info, dict):
        node_id = remote_info.get("node_id")
    if not node_id:
        node_id = (ctx.db.get(local_path) or {}).get("remote_node_id")
    ctx.db.upsert({
        "local_path": local_path,
        "remote_path": remote_path,
        "remote_node_id": node_id,
        "sha1": sha,
        "claimed_size": claimed_size,
        "claimed_mtime": claimed_mtime,
        "local_inode": known["inode"],
        "local_mtime": known["mtime"],
        "state": "synced",
    })


def _mark_conflict(local_path, remote_path, remote_info, row, ctx):
    """The row remembers the Proton version that was saved as the copy.

    A later pass compares the listing with it. Unchanged means the person's
    choice can be sent. Changed means Proton moved on and gets a new copy.
    """
    info = remote_info if isinstance(remote_info, dict) else {}
    try:
        st = os.stat(local_path)
        inode, mtime = st.st_ino, st.st_mtime
    except OSError:
        inode, mtime = None, None
    ctx.db.upsert({
        "local_path": local_path,
        "remote_path": remote_path,
        "remote_node_id": info.get("node_id") or (row or {}).get("remote_node_id"),
        "sha1": _ps._optional_sha1(info.get("sha1")),
        "claimed_size": _ps._claimed_size_of(info),
        "claimed_mtime": _ps._remote_mtime_seconds(info.get("mtime")),
        "local_inode": inode,
        "local_mtime": mtime,
        "state": "conflict",
    })


def _is_web_marker(local_path):
    """True when this file is the stand-in for a Proton document."""
    try:
        if os.path.getsize(local_path) > 4096:
            return False
        with open(local_path, "r", encoding="utf-8", errors="replace") as handle:
            line = handle.readline(200)
    except OSError:
        return False
    return line.startswith("Proton web document")


def _write_web_marker(local_path):
    """Write the stand-in, or leave a real file that already uses this name."""
    if os.path.isdir(local_path):
        return False
    if os.path.isfile(local_path):
        return _is_web_marker(local_path)
    parent = os.path.dirname(local_path) or "."
    os.makedirs(parent, exist_ok=True)
    temporary = os.path.join(parent, ".proton-sync-marker-tmp")
    text = (
        WEB_DOCUMENT_LINE + "\n"
        "The Proton CLI has no file body for a document or a spreadsheet.\n"
    )
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, local_path)
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass
        return False
    return True


def _mark_document(local_path, remote_path, remote_info, ctx):
    print("[download-skipped] " + _(
        "Proton document or spreadsheet left unchanged: {p}").format(p=remote_path))
    if ctx.dry_run:
        return
    if os.path.isfile(local_path) and not _is_web_marker(local_path):
        return
    if not _write_web_marker(local_path):
        claimed_size = None
        sha = None
        claimed_mtime = None
        node_id = None
        if isinstance(remote_info, dict):
            claimed_size = remote_info.get("claimed_size")
            sha = remote_info.get("sha1")
            claimed_mtime = _ps._remote_mtime_seconds(remote_info.get("mtime"))
            node_id = remote_info.get("node_id")
        ctx.db.upsert({
            "local_path": local_path,
            "remote_path": remote_path,
            "remote_node_id": node_id,
            "sha1": sha,
            "claimed_size": claimed_size,
            "claimed_mtime": claimed_mtime,
            "local_inode": None,
            "local_mtime": None,
            "state": "error",
        })
        return
    _save_synced(local_path, remote_path, remote_info, ctx)


def _set_state(row, state, ctx):
    if ctx.dry_run or not row:
        return
    stored = dict(row)
    stored["state"] = state
    ctx.db.upsert(stored)


def _conflict_path(local_path):
    """A conflict-copy name that is not in use yet."""
    directory = os.path.dirname(local_path)
    stem, ext = os.path.splitext(os.path.basename(local_path))
    candidate = os.path.join(directory, stem + _CONFLICT_MARK + ext)
    number = 2
    while os.path.lexists(candidate):
        candidate = os.path.join(
            directory, "{s} (proton conflict {n}){e}".format(s=stem, n=number, e=ext))
        number += 1
    return candidate


def _is_conflict_copy(name):
    stem, _ext = os.path.splitext(name)
    return bool(_CONFLICT_STEM.search(stem))


def _conflict_copies(local_path):
    """Conflict copies of this file that are still in its folder."""
    directory = os.path.dirname(local_path) or "."
    stem, ext = os.path.splitext(os.path.basename(local_path))
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    found = []
    for name in names:
        other_stem, other_ext = os.path.splitext(name)
        if other_ext != ext or not _is_conflict_copy(name):
            continue
        if _CONFLICT_STEM.sub("", other_stem) == stem:
            found.append(os.path.join(directory, name))
    return sorted(found)
