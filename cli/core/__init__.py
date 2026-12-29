"""R1's local-first inventory and reconciliation core."""

from .coordinator import LocalRunResult, RunItem, run_local_only
from .volume_identity import VolumeIdentity, VolumeIdentityError, resolve_volume_identity
from .fireshare_remote import (
    CapabilityState, FireshareCapabilities, FireshareLookup,
    FireshareMediaKind, FireshareRemoteAdapter, PrivacyState,
    RemoteCheckState,
)
from .fireshare_upload import (
    PrivateDefaultProof, UploadResult, UploadState, upload_pending_occurrence,
)
from .inventory import (
    ContentVerification, ImportPolicy, InventoryEntry, LocalPlanEntry,
    ScanResult, SourceStatus, default_database_path, read_local_plan,
    read_source_status, scan_source, verify_content,
)
from .legacy_evidence import LegacyEvidenceError, LegacyImportResult, import_legacy_evidence

__all__ = [
    "CapabilityState", "ContentVerification", "FireshareCapabilities",
    "FireshareLookup", "FireshareMediaKind", "FireshareRemoteAdapter",
    "ImportPolicy", "InventoryEntry", "LocalRunResult", "LegacyEvidenceError", "LegacyImportResult",
    "LocalPlanEntry", "PrivacyState", "RemoteCheckState", "PrivateDefaultProof",
    "RunItem", "ScanResult", "SourceStatus", "UploadResult", "UploadState", "VolumeIdentity", "VolumeIdentityError",
    "default_database_path", "import_legacy_evidence", "read_local_plan",
    "read_source_status", "resolve_volume_identity", "run_local_only", "scan_source", "upload_pending_occurrence", "verify_content",
]
