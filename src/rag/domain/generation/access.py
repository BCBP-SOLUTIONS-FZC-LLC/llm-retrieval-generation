"""Which collections a tender-less artefact was built from (ART-10).

Pure: the repository hands over what the retrieval sets recorded, this decides what to check.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class RecordedCollections:
    """What the retrieval sets of one artefact recorded.

    ``chunk_collection_ids`` are the collections of the chunks the answer was built from;
    ``filter_sets`` are the sets' recorded filters, whose ``collection_ids`` are the NAMED
    collections. ``resolved_collection_ids`` is deliberately not read: a collection that merely
    sat in scope is not one the text came from.
    """

    chunk_collection_ids: tuple[UUID, ...] = ()
    filter_sets: tuple[object, ...] = ()

    def target(self) -> tuple[UUID, ...] | None:
        """Sorted distinct ids to authorize; ``()`` where none were recorded.

        ``None`` where a recorded id cannot be read: an unverifiable record is never a pass.
        """
        found = set(self.chunk_collection_ids)
        for fs in self.filter_sets:
            if not isinstance(fs, Mapping):
                return None
            raw = fs.get("collection_ids")
            if raw is None:
                continue
            if not isinstance(raw, list):
                return None
            for item in raw:
                try:
                    found.add(UUID(str(item)))
                except ValueError:
                    return None
        return tuple(sorted(found))
