#!/usr/bin/env python3
"""Authorize Tenazas for Google Drive (read) and Sheets (read/write).

Run it on a computer with a browser, not on the NAS:
    python scripts/google_workspace_auth.py path/to/client_secret.json out-token.json
then copy out-token.json to /home/tenazas/.openclaw/google-workspace-token.json
inside the openclaw container (or set TENAZAS_GOOGLE_TOKEN to its path).

It uses the loopback redirect: Google retired the copy-a-code (oob) flow that
gcal-auth.py relies on. The token file holds a refresh token: keep it out of git.
"""

import json
import sys

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    from google_auth_oauthlib.flow import InstalledAppFlow

    secrets_path, out_path = sys.argv[1], sys.argv[2]
    flow = InstalledAppFlow.from_client_secrets_file(secrets_path, SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    with open(secrets_path, encoding="utf-8") as fh:
        client = json.load(fh).get("installed") or {}
    token = {
        "client_id": creds.client_id or client.get("client_id"),
        "client_secret": creds.client_secret or client.get("client_secret"),
        "refresh_token": creds.refresh_token,
        "scopes": SCOPES,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(token, fh, indent=2)
    print(f"Token guardado en {out_path}. Copialo al contenedor y borrá esta copia.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
