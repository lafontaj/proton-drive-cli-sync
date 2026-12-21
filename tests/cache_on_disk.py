"""Read and replace the engine's local cache in a test's isolated home,
wherever it lives: the sync database (once the engine moved it there) or the
JSON file (before). Tests that used to open ``<name>.cache`` go through here."""

import json
import os
import time

import local_cache
import syncdb


def cache_dir(home):
    return os.path.join(str(home), ".proton-drive-sync", "cache")


def read(home, cfg):
    """The whole cache ({path: entry, "__meta__": ...}), or None."""
    return local_cache.read_all(str(cfg), cache_dir(home))


def write(home, cfg, data):
    """Replace the whole cache by ``data`` (an older engine's state, say)."""
    db_file = local_cache.db_path(str(cfg), cache_dir(home))
    if os.path.exists(db_file):
        with syncdb.SyncDB(db_file) as db:
            mark = db.local_migrated()
            if mark is not None:
                db.local_replace_all(
                    {k: local_cache.dumps(v) for k, v in data.items()
                     if k != local_cache.META_KEY},
                    (local_cache.dumps(data[local_cache.META_KEY])
                     if local_cache.META_KEY in data else None),
                    mark)
                return
    path = local_cache.json_path(str(cfg), cache_dir(home))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
