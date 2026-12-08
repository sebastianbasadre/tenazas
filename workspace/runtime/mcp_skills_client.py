"""VM-side fixed SSH capability to the NAS skills runner (notes, graph, documents).

Its own key, forced on the NAS to skills_mcp_runner.py, separate from the job
assistant's key: revoking one never revokes the other. The key-file checks are
the applications client's, inherited; the call is repeated here rather than
shared because the applications client is installed on the VM as reviewed and
this release does not touch it.
"""

import json
import subprocess

from workspace.runtime.mcp_applications_client import ApplicationsClient
from workspace.runtime.mcp_skills_contract import validate

# The OAuth proxy gives up on the gateway after 5 s; answer before it does.
SSH_TIMEOUT = 4
MAX_RESPONSE = 1024**2


class SkillsClient(ApplicationsClient):
    def call(self, name, arguments):
        validate(name, arguments)
        try:
            result = subprocess.run(
                [
                    "/usr/bin/ssh",
                    "-F",
                    "/dev/null",
                    "-T",
                    "-p",
                    "4822",
                    "-i",
                    str(self.key),
                    "-o",
                    "IdentitiesOnly=yes",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ConnectTimeout=3",
                    "-o",
                    "UpdateHostKeys=no",
                    "-o",
                    "UserKnownHostsFile=" + str(self.known_hosts),
                    "sbasadre@192.168.2.2",
                ],
                # UTF-8, not \u escapes: a full-length note in emoji stays under the
                # runner's 16 KiB limit (4 bytes a character instead of 12).
                input=json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False).encode(),
                capture_output=True,
                timeout=SSH_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Skills service unavailable") from None
        if result.returncode or len(result.stdout) > MAX_RESPONSE:
            raise ValueError("Skills service unavailable")
        value = json.loads(result.stdout)
        if not isinstance(value, dict) or set(value) != {"ok", "data"} or not isinstance(value["ok"], bool):
            raise ValueError("Invalid skills service response")
        return value
