"""
Deprecated: these functions now live in esi_client.py (which is what
app.py and the rest of the project actually import from). This module
used to duplicate them but was missing its own imports (requests,
get_headers, BASE_URL), so running it directly raised a NameError.

Kept only as a compatibility shim in case anything still imports from
this path. Safe to delete this file entirely -- esi_client.py has the
real implementation.
"""
from esi_client import fetch_all_pages, fetch_wallet_transactions, fetch_wallet_journal

__all__ = ["fetch_all_pages", "fetch_wallet_transactions", "fetch_wallet_journal"]
