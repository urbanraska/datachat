"""Masking of sample values before they can reach a prompt.

Two layers, same interface:

* RegexMasker: free, offline, deterministic. Catches e-mails and long digit runs and truncates. It only knows the
  patterns written here, so it misses names, street addresses and unusual phone formats.
* SdpMasker: Google Cloud Sensitive Data Protection (the DLP API). A managed detector for many more kinds of personal
  data. It is OPT-IN (DATACHAT_MASKER=sdp), runs after the regex layer, and FAILS CLOSED: if the service is unreachable
  or errors, the regex-masked values are returned and the failure is logged, never the raw ones.

Where masking runs: once per session, on the few sample values read during introspection (<= ~16 values per text
column). It does not run per question and it does not touch result rows, which the model never sees.
Personal-data columns that are declared by name (PII_COLUMNS in coffee_pg.py) get NO samples at all: not
masking, but not reading them in the first place, which is stronger.

Cost note (check current pricing): content inspection is billed per byte; a few KB of samples per session is far
inside the free monthly allowance, which is the reason for masking at introspection rather than on every answer.
"""
from __future__ import annotations

from typing import Any, Protocol

from . import config, obs
from .schema import mask_sample

DEFAULT_INFO_TYPES = ["PERSON_NAME", "EMAIL_ADDRESS", "PHONE_NUMBER", "STREET_ADDRESS", "CREDIT_CARD_NUMBER", "IBAN_CODE"]


class Masker(Protocol):
    name: str

    def mask_many(self, values: list[str]) -> list[str]: ...


class RegexMasker:
    name = "regex"

    def mask_many(self, values: list[str]) -> list[str]:
        return [mask_sample(v) for v in values]


class SdpMasker:
    """Calls DLP `deidentify_content` on a one-column table, replacing each finding with its info-type name,
    for example "Call Maria on 555..." becomes "Call [PERSON_NAME] on [PHONE_NUMBER]"."""
    name = "sdp"
    BATCH = 400

    def __init__(self, project: str | None = None, client: Any = None, info_types: list[str] | None = None):
        self.project = project or config.GCP_PROJECT
        self._client = client
        self.info_types = info_types or DEFAULT_INFO_TYPES
        self._regex = RegexMasker()

    @property
    def client(self):
        if self._client is None:
            from google.cloud import dlp_v2          # lazy: only needed when SDP is enabled
            self._client = dlp_v2.DlpServiceClient()
        return self._client

    def _request(self, values: list[str]) -> dict:
        info = [{"name": n} for n in self.info_types]
        return {
            "parent": f"projects/{self.project}/locations/global",
            "inspect_config": {"info_types": info, "min_likelihood": "POSSIBLE"},
            "deidentify_config": {"info_type_transformations": {"transformations": [
                {"primitive_transformation": {"replace_with_info_type_config": {}}}]}},
            "item": {"table": {"headers": [{"name": "v"}],
                               "rows": [{"values": [{"string_value": v}]} for v in values]}},
        }

    def mask_many(self, values: list[str]) -> list[str]:
        first = self._regex.mask_many(values)            # always apply the free layer first
        if not first or not self.project:
            if first and not self.project:
                obs.log("sdp_skipped", "WARNING", reason="no GCP project configured")
            return first
        out: list[str] = []
        try:
            for i in range(0, len(first), self.BATCH):
                chunk = first[i:i + self.BATCH]
                resp = self.client.deidentify_content(request=self._request(chunk))
                rows = resp.item.table.rows
                if len(rows) != len(chunk):
                    raise ValueError("unexpected number of rows returned")
                out.extend(r.values[0].string_value for r in rows)
        except Exception as e:                           # fail closed: keep the regex-masked values
            obs.log("sdp_failed", "WARNING", error_type=type(e).__name__, values=len(first))
            return first
        obs.log("sdp_masked", values=len(out))
        return out


def get_masker() -> Masker:
    if config.MASKER.lower() == "sdp":
        return SdpMasker()
    return RegexMasker()
