"""Catalog ingestion.

The snapshot is the mandatory, frozen evaluation dataset. It is read verbatim,
its SHA-256 is verified against the value recorded in :mod:`alfiq.config`, and
the envelope's ``product_count`` is cross-checked against the real array length.
Nothing here ever writes to the snapshot file.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import EXPECTED_SNAPSHOT_SHA256, SNAPSHOT_PATH


@dataclass
class Snapshot:
    """The raw snapshot plus everything the loader learned about it."""

    source: str | None
    snapshot_date: str | None
    currency: str
    declared_product_count: int | None
    note: str | None
    records: list[dict[str, Any]]
    sha256: str
    path: Path
    warnings: list[str] = field(default_factory=list)

    @property
    def actual_product_count(self) -> int:
        return len(self.records)


class SnapshotLoader:
    """Loads ``data/alfiq_catalog_snapshot.json`` (offline, mandatory source)."""

    def __init__(self, path: Path | str = SNAPSHOT_PATH, *, expected_sha256: str | None = EXPECTED_SNAPSHOT_SHA256):
        self.path = Path(path)
        self.expected_sha256 = expected_sha256

    def load(self) -> Snapshot:
        raw_bytes = self.path.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        warnings: list[str] = []
        if self.expected_sha256 and digest != self.expected_sha256:
            warnings.append(
                f"snapshot_checksum_mismatch: expected {self.expected_sha256}, got {digest}"
            )

        payload = json.loads(raw_bytes.decode("utf-8"))

        # The root is an OBJECT, not an array. Tolerate a bare array anyway so a
        # reviewer pointing the loader at a different export gets a warning, not
        # a stack trace.
        if isinstance(payload, list):
            warnings.append("snapshot_root_is_array: expected an object envelope")
            envelope: dict[str, Any] = {}
            records = payload
        else:
            envelope = payload
            records = list(envelope.get("products") or [])
            if not isinstance(envelope.get("products"), list):
                warnings.append("snapshot_products_missing_or_not_a_list")

        declared = envelope.get("product_count")
        if isinstance(declared, int) and declared != len(records):
            warnings.append(
                f"product_count_mismatch: envelope says {declared}, array holds {len(records)}"
            )

        # `source` tagging (§6.4 stage 1) happens on a copy; the input dicts are
        # never mutated in place because the same objects feed the quality report.
        tagged = [{**rec, "source": "snapshot"} for rec in records]

        return Snapshot(
            source=envelope.get("source"),
            snapshot_date=envelope.get("snapshot_date"),
            currency=str(envelope.get("currency") or "USD").upper(),
            declared_product_count=declared if isinstance(declared, int) else None,
            note=envelope.get("note"),
            records=tagged,
            sha256=digest,
            path=self.path,
            warnings=warnings,
        )
