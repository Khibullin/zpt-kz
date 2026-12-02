"""Small derived upload metadata; the complete source stays in Activity.details."""

HISTORY_KEYS = (
    'audit_source', 'filename', 'label', 'schema_version', 'supplier_id',
    'total_batches', 'next_batch', 'next_upload_batch',
)


def history_metadata(details):
    # Keep absent keys absent: missing next_upload_batch differs from null.
    return {key: details[key] for key in HISTORY_KEYS if key in details} if isinstance(details, dict) else {}
