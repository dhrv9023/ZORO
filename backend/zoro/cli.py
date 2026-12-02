"""`python -m zoro keys ...`: manage provider API keys without exposing them on screen."""

from __future__ import annotations

import getpass
import sys
from typing import cast

from zoro.config import AppConfig
from zoro.intelligence.catalog import CATALOG, CLOUD_PROVIDER_IDS, CloudProviderId
from zoro.security.keystore import InvalidKeyFormat, KeyStore, KeyStoreError

USAGE = (
    "usage: python -m zoro keys list\n"
    "       python -m zoro keys set <provider>\n"
    "       python -m zoro keys delete <provider>\n"
    f"providers: {', '.join(CLOUD_PROVIDER_IDS)}"
)


def keys_command(argv: list[str]) -> int:
    store = KeyStore(AppConfig())
    if argv == ["list"]:
        for provider in CLOUD_PROVIDER_IDS:
            status = store.status(provider)
            state = f"configured ({status.source})" if status.configured else "not set"
            if status.error:
                state = status.error
            print(f"{provider:<11} {CATALOG[provider].name:<28} {state}")
        return 0
    if len(argv) != 2 or argv[0] not in ("set", "delete") or argv[1] not in CLOUD_PROVIDER_IDS:
        print(USAGE, file=sys.stderr)
        return 2
    provider = cast(CloudProviderId, argv[1])
    try:
        if argv[0] == "delete":
            print("Removed." if store.delete(provider) else "No stored key.")
            return 0
        key = getpass.getpass(f"Paste the {CATALOG[provider].name} API key (input hidden): ")
        store.set(provider, key)
    except (InvalidKeyFormat, KeyStoreError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print("Saved to Windows Credential Manager. Enable the provider in ZORO's AI settings to use it.")
    return 0
