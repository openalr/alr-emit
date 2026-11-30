"""Print the reply text of a Claude Code hook answer read on stdin (./show.sh).

The hook answers an in-session command with a JSON object whose "reason" is the
text the session displays. This file reads stdin and nothing else.
"""

import json
import sys

print(json.load(sys.stdin)["reason"])
