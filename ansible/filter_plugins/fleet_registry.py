"""Whether the site's fleet registry shows a Pi registered from the boot it is running (verify-pi.yml, issue #297).

verify-pi reads the site's registry contract, /fleet/registry.json, once per run, and asks this filter about each Pi.
A Pi is registered when the registry lists exactly one machine with its serial, whose newest network-state record is
of the boot the Pi is running and is of the boot the site has it registered from ("network": "boot_id" and
"current_boot"), and which spoke no more than fresh_s seconds before the registry was made ("last_seen" against
"generated_at": two times of the same document, so neither the controller's clock nor the Pi's enters).

The registry has no "online": a Pi that has just sent its shutdown notice still counts as heard from just now.
verify-pi asserts on the Pi itself, at the collection before the read and again after it, that the fleet agent
(which sends that notice when it stops) is active.

Text from the answer is a web answer: it reaches a failure message only as printable ASCII, cut short, and no
failure message carries a Jinja opener ("{{", "{%", "{#"), whichever ansible-core renders it.
"""

import json
import re
from datetime import datetime

SHOWN = 200  # characters of a bad answer shown in a failure message


def _printable(value, limit=SHOWN):
    """value as text, printable ASCII only, at most limit characters."""
    return re.sub(r"[^\x20-\x7e]", "?", str(value))[:limit]


def _inert(message):
    """message with each Jinja opener broken up ("{{" to "{ {"), so it cannot be rendered as a template."""
    return re.sub(r"\{(?=[{%#])", "{ ", message)


def _time(value):
    """A registry time (ISO 8601 with its offset) as an aware datetime, or None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _document(answer):
    """(the registry document, None) or (None, why every Pi fails) from ansible.builtin.uri's result."""
    if not isinstance(answer, dict):
        return None, "the site's /fleet/registry.json was not read"
    if answer.get("status") != 200:
        return None, (f"the site's /fleet/registry.json answered {_printable(answer.get('status'))}: "
                      f"{_printable(answer.get('msg', ''))}")
    content = answer.get("content")
    try:
        document = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        document = None
    if (not isinstance(document, dict) or not isinstance(document.get("machines"), list)
            or _time(document.get("generated_at")) is None):
        return None, ("the site's /fleet/registry.json is not the registry contract "
                      f"(a JSON object with \"machines\" and \"generated_at\"): {_printable(content)}")
    return document, None


def _fault(document, serial, boot_id, fresh_s):
    """Why the registry does not show this Pi registered from boot boot_id, or "" if it does."""
    entries = [m for m in document["machines"] if isinstance(m, dict) and m.get("serial") == serial]
    if len(entries) != 1:
        return f"the site's registry lists {len(entries)} machines with serial {serial}, not one"
    (entry,) = entries
    network = entry.get("network")
    record_boot = network.get("boot_id") if isinstance(network, dict) else None
    current = network.get("current_boot") if isinstance(network, dict) else None
    if not record_boot:
        return (f"the site holds no network-state record of {serial}, so its registration cannot be matched to "
                f"this boot ({boot_id})")
    if record_boot != boot_id:
        if current is True:
            return f"the site has {serial} registered from boot {_printable(record_boot)}, not this boot ({boot_id})"
        return (f"the site holds no network-state record of this boot ({boot_id}) of {serial} (its newest is of boot "
                f"{_printable(record_boot)}), so its registration cannot be matched to this boot")
    if current is not True:
        return (f"the site's newest network-state record of {serial} is of this boot ({boot_id}), but it has {serial} "
                "registered from another boot")
    generated, seen = _time(document["generated_at"]), _time(entry.get("last_seen"))
    if seen is None:
        return (f"the site's registry gives no time when {serial} last spoke "
                f"(last_seen: {_printable(entry.get('last_seen'))})")
    age = (generated - seen).total_seconds()
    if age > fresh_s:
        return (f"{serial} last spoke at {_printable(entry['last_seen'])}, {age:.0f} s before the registry was made "
                f"at {_printable(document['generated_at'])}: more than {fresh_s} s")
    return ""


def fleet_registry_faults(answer, pis, fresh_s):
    """For each [serial, boot_id, ...] in pis, why the registry does not show it registered from that boot ("" if it
    does). answer is ansible.builtin.uri's result for /fleet/registry.json."""
    document, why = _document(answer)
    if document is None:
        return [_inert(why) for _ in pis]
    return [_inert(_fault(document, pi[0], pi[1], int(fresh_s))) for pi in pis]


class FilterModule:
    def filters(self):
        return {"fleet_registry_faults": fleet_registry_faults}
